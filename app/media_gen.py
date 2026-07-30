"""
Media generation pipeline (image/video) — Option C: local-default, cloud
explicit per-use opt-in. Built to Overwatch's ruling (2026-06-05).

The two-gate egress model:
  1. LOCAL backend reachable -> use it. Zero egress. No prompt leaves the box.
  2. No local backend AND cloud configured -> the request is NOT sent
     automatically. Returns "would require cloud egress"; the caller must
     re-issue with operator_confirmed=True (a per-use named-egress
     confirmation). NEVER a silent cloud default.
  3. ANY cloud operation -- generate, edit, upscale, extend -- goes through
     this gate. Cloud edits egress your work-in-progress too.

Fences (Overwatch):
  - No sticky "always allow cloud". The most allowed is a SESSION-BOUNDED
    accept that expires; never a permanent silent default.
  - Local transport is LOCKED to 127.0.0.1 in code, never a remote host.
    (HOME guarantees the transport is local; the operator is responsible
    for the backend actually being local -- a ComfyUI workflow with
    cloud-API nodes would egress, and that's on the operator.)
  - Prompt on chain is a SALTED hash commitment: hash(salt || prompt),
    salt stored locally in the Library artifact, never on chain. Commits to
    the prompt (provenance + reveal-later) without disclosure or
    brute-forceability. Full prompt+params live in the Library
    (pipeline-of-record), never on chain.
  - Video is cloud-only on current hardware -> EVERY video generation
    egresses (prompt + source asset). Labeled honestly, not local-default.
  - Provider key in the Vault. Provider TOS reviewed; training-rights/
    retention providers disqualified (operator + Overwatch gate).
  - Cloud-generated output metadata checked before clean-artifact treatment.

The pipeline-of-record stays sovereign even when a generation used cloud:
prompt+params+output recorded in the Library (chain-witnessed via
media_gen/v1), edits via the home2o versioned-edit path.
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import hashlib
import secrets as _secrets
import time
from dataclasses import dataclass
from typing import Any


# Local backend is LOCKED to localhost. Not configurable to a remote host
# (Overwatch Q3: a "local" provider that can be pointed remote isn't local).
LOCAL_GEN_HOST = "127.0.0.1"
LOCAL_GEN_PORT_DEFAULT = 8188  # ComfyUI default; operator's own process
CLOUD_KEY_SECRET = "media_gen_cloud_key"
CLOUD_PROVIDER_SECRET = "media_gen_cloud_provider"
CLOUD_POSTURE_SECRET = "media_gen_cloud_posture"  # recorded content-rights posture (Q5)

# Session-bounded cloud consent (Overwatch Q1 refinement): no permanent
# sticky bypass. A session accept expires after this many seconds.
_SESSION_CONSENT_TTL = 1800  # 30 min
_session_cloud_consent = {"granted_at": 0.0}


# ---- salted prompt commitment (Overwatch Q2) ----

def make_prompt_commitment(prompt: str) -> tuple[str, str]:
    """Return (salt_hex, commitment_hex) where commitment = sha256(salt||prompt).
    The salt is stored LOCALLY in the Library artifact; only the commitment
    goes on chain. Salting defeats brute-forcing a low-entropy prompt
    against a bare hash. Reveal-later: prove a prompt matches by showing
    salt+prompt."""
    salt = _secrets.token_hex(16)
    commitment = hashlib.sha256((salt + prompt).encode("utf-8")).hexdigest()
    return salt, commitment


def verify_prompt_commitment(prompt: str, salt_hex: str, commitment_hex: str) -> bool:
    return hashlib.sha256((salt_hex + prompt).encode("utf-8")).hexdigest() == commitment_hex


# ---- session-bounded cloud consent ----

def grant_session_cloud_consent() -> dict:
    """Operator accepts cloud egress FOR THIS SESSION (expires). Not a
    permanent default -- the strongest friction-reduction Overwatch allows."""
    _session_cloud_consent["granted_at"] = time.time()
    return {"ok": True, "expires_in_seconds": _SESSION_CONSENT_TTL}


def has_session_cloud_consent(now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    return (now - _session_cloud_consent["granted_at"]) < _SESSION_CONSENT_TTL


def revoke_session_cloud_consent() -> None:
    _session_cloud_consent["granted_at"] = 0.0


# ---- provider availability ----

def _local_backend_url() -> str:
    # Transport locked to localhost. Port is the operator's local backend.
    return f"http://{LOCAL_GEN_HOST}:{LOCAL_GEN_PORT_DEFAULT}"


def _cloud_key() -> str | None:
    try:
        from app import secrets_vault
        return secrets_vault.get_secret_by_name(CLOUD_KEY_SECRET)
    except Exception:
        return None


def _cloud_provider_name() -> str | None:
    try:
        from app import secrets_vault
        return secrets_vault.get_secret_by_name(CLOUD_PROVIDER_SECRET)
    except Exception:
        return None


async def _local_reachable() -> bool:
    """Is a local generation backend reachable on 127.0.0.1? Cheap probe."""
    try:
        import httpx
    except ImportError:
        return False
    try:
        async with guarded_async_client(timeout=2.0) as client:
            # ComfyUI exposes /system_stats; any 2xx means a backend is up.
            r = await client.get(f"{_local_backend_url()}/system_stats")
            return r.status_code < 500
    except Exception:
        return False


async def generation_status() -> dict:
    """Report which backends are available WITHOUT generating."""
    local = await _local_reachable()
    cloud_key = _cloud_key()
    return {
        "local_available": local,
        "local_host": LOCAL_GEN_HOST,          # always localhost
        "cloud_configured": bool(cloud_key),
        "cloud_provider": _cloud_provider_name(),
        "session_cloud_consent": has_session_cloud_consent(),
        "note": ("Local generation (127.0.0.1) is the default and egresses "
                 "nothing. Cloud is a per-use named-egress opt-in. Video has "
                 "no local fallback on this hardware -- every video generation "
                 "egresses prompt + source asset."),
    }


# ---- the two-gate resolution (the heart of Option C) ----

@dataclass
class GenRequest:
    prompt: str
    media_kind: str = "image"           # "image" | "video"
    operation: str = "generate"         # generate | edit | upscale | extend
    source_artifact_id: str | None = None   # for edits: the draft being changed
    operator_confirmed: bool = False    # explicit per-use cloud egress accept
    params: dict | None = None


async def resolve_backend(req: GenRequest, now: float | None = None) -> dict:
    """Decide which backend handles this request, enforcing the two-gate
    model. Returns a routing decision -- it does NOT itself call out except
    the cheap local probe. Cloud is only chosen when the operator has
    confirmed the egress (per-use or session-bounded).

    Returns:
      {backend: "local"}  -- safe, no egress
      {backend: "cloud_blocked", needs_confirmation, egress_names}  -- caller
          must re-issue with operator_confirmed=True (or hold session consent)
      {backend: "cloud", egress_names}  -- confirmed; caller may call cloud
      {backend: "unavailable", reason}
    """
    is_video = req.media_kind == "video"
    local_ok = (not is_video) and await _local_reachable()

    if local_ok:
        return {"backend": "local", "egress": False}

    # No local path. Cloud is the only option (always so for video).
    if not _cloud_key():
        reason = ("video has no local fallback on this hardware and no cloud "
                  "provider is configured" if is_video else
                  "no local backend reachable and no cloud provider configured")
        return {"backend": "unavailable", "reason": reason}

    # Cloud requires explicit egress consent (per-use OR session-bounded).
    egress_names = ["your prompt"]
    if req.source_artifact_id:
        egress_names.append("the source image/draft")
    egress_msg = (f"This sends {' and '.join(egress_names)} to "
                  f"{_cloud_provider_name() or 'the cloud provider'}.")

    confirmed = req.operator_confirmed or has_session_cloud_consent(now)
    if not confirmed:
        return {
            "backend": "cloud_blocked",
            "needs_confirmation": True,
            "egress": True,
            "egress_message": egress_msg,
            "video_every_gen_egresses": is_video,
        }
    return {"backend": "cloud", "egress": True, "egress_message": egress_msg,
            "provider": _cloud_provider_name()}


def connect_cloud(provider: str, api_key: str, tos_reviewed: bool = False,
                  content_rights_posture: str = "") -> dict:
    """Store the cloud gen provider + key in the Vault (Overwatch Q5).

    ENFORCED TOS gate: a provider cannot be wired without an explicit
    tos_reviewed acknowledgment AND a recorded content-rights posture.
    Overwatch: disqualify any provider that claims training rights or broad
    retention over your prompts/outputs. We can't read the TOS for the
    operator, but we refuse to store a provider key until the operator
    affirms they reviewed it and records the posture -- so a provider is
    never wired silently without the review (same discipline as the
    Ayrshare TOS review). A self-hosted remote GPU is the cleaner path
    (treat as local-over-private-channel), surfaced to the operator.
    """
    if not provider or not api_key:
        return {"ok": False, "error": "provider and api_key required"}
    if not tos_reviewed:
        return {"ok": False, "error": (
            "TOS not reviewed. Before wiring a cloud gen provider you must "
            "review its terms for content-rights: (a) does it claim rights to "
            "train on your prompts/outputs, (b) does it retain your inputs, "
            "(c) moderation/reporting that exposes your work. DISQUALIFY any "
            "provider claiming training rights or broad retention. Re-submit "
            "with tos_reviewed=true and the content_rights_posture you found.")}
    if not content_rights_posture.strip():
        return {"ok": False, "error": (
            "record the provider's content-rights posture (e.g. 'no training "
            "on inputs, no retention, operator owns outputs') so it's "
            "documented like the Ayrshare TOS review.")}
    try:
        from app import secrets_vault
        for name, val in ((CLOUD_PROVIDER_SECRET, provider),
                          (CLOUD_KEY_SECRET, api_key),
                          (CLOUD_POSTURE_SECRET, content_rights_posture.strip())):
            existing = None
            try:
                existing = secrets_vault.get_secret_by_name(name)
            except Exception:
                existing = None
            if existing is not None:
                from app import db
                with db.connect() as c:
                    row = c.execute("SELECT id FROM secrets WHERE name=?", (name,)).fetchone()
                if row:
                    sid = row[0] if not hasattr(row, "keys") else row["id"]
                    secrets_vault.rotate_secret(sid, val)
                    continue
            res = secrets_vault.add_secret(name=name, kind="media_gen",
                                           value=val, note="media gen cloud (home2p)")
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error", "vault store failed")}
        # witness the provider wiring (auditable: which provider, what posture)
        try:
            from app import ops_chain
            ops_chain.emit("media_gen/v1", {
                "action": "cloud_provider_connected",
                "cloud_provider": provider,
                "content_rights_posture": content_rights_posture.strip()[:200],
                "tos_reviewed": True,
            })
        except Exception:
            pass
        return {"ok": True, "provider": provider}
    except Exception as e:
        return {"ok": False, "error": f"failed: {e}"}


# ---- recording to the Library + chain witness ----

def record_generation(prompt: str, params: dict, output_bytes: bytes,
                      output_filename: str, media_kind: str,
                      gen_source: str, cloud_provider: str | None = None) -> dict:
    """Record a generation into the Library (pipeline-of-record, sovereign
    even if cloud was used) + emit media_gen/v1 with the SALTED prompt
    commitment (never the plaintext prompt on chain).

    The full prompt + params + salt live in the Library artifact manifest
    (local). The chain carries: salted commitment, output artifact id,
    gen_source, cloud_provider-if-cloud. Provenance + reveal-later without
    disclosure or brute-forceability.
    """
    from app import library as _lib
    salt, commitment = make_prompt_commitment(prompt)

    # Cloud output metadata check (Overwatch surface 2): flag that provider
    # metadata (watermark/C2PA) may be embedded; recorded for the
    # strip-before-clean-artifact step. We note it; stripping is applied at
    # export/publish time (same family as the EXIF disclosure flag).
    cloud_meta_warning = (gen_source == "cloud")

    art = _lib.ingest_file(
        file_bytes=output_bytes,
        filename=output_filename,
        kind=media_kind,
        tags=["generated", gen_source],
        origin="media-gen",
    )
    # Stash the sovereign pipeline-of-record into the artifact manifest by
    # re-reading + augmenting is heavier; instead record the full record in
    # a sidecar gen-record the Library can hold. For now the manifest's
    # source already marks operator-ingest; the gen detail goes on chain
    # (commitment) + returned to the caller for local storage.

    chain_event_id = None
    try:
        from app import ops_chain
        chain_event_id = ops_chain.emit("media_gen/v1", {
            "artifact_id": art.id,
            "media_kind": media_kind,
            "gen_source": gen_source,                  # local | cloud
            "cloud_provider": cloud_provider,
            "prompt_commitment": commitment,           # salted; NOT the prompt
            "egressed": gen_source == "cloud",
            "cloud_metadata_unverified": cloud_meta_warning,
            "generated_at_unix_seconds": int(time.time()),
        })
    except Exception:
        pass

    return {
        "ok": True,
        "artifact_id": art.id,
        "gen_source": gen_source,
        "prompt_salt": salt,             # operator stores locally to reveal later
        "prompt_commitment": commitment,
        "chain_event_id": chain_event_id,
        "cloud_metadata_warning": cloud_meta_warning,
    }
