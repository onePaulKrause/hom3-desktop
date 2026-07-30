"""NFT library viewer (homev1p). Read-only, provider-agnostic, egress
DISCLOSED: chains/RPCs are config in data/nft_settings.json (your own node,
a public RPC, or a keyed endpoint via env-var NAME — keys never in files),
and every configured RPC + the IPFS gateway shows up in the Security tab's
declared egress. Manual add (contract + tokenId) always works via
tokenURI/uri; wallet auto-discovery is best-effort log scanning and says so.
HOME never holds keys and never signs — view-only by construction.
"""
from __future__ import annotations

import json
import urllib.request
from app import net
from pathlib import Path

_SETTINGS = Path(__file__).resolve().parent.parent / "data" / "nft_settings.json"
_LIB = Path(__file__).resolve().parent.parent / "data" / "nft_library.json"

_DEFAULTS = {
    "chains": {
        "ethereum": {"rpc": "https://eth.llamarpc.com", "chain_id": 1},
        "polygon": {"rpc": "https://polygon-rpc.com", "chain_id": 137},
    },
    "ipfs_gateway": "https://ipfs.io/ipfs/",
}


def settings() -> dict:
    cfg = json.loads(json.dumps(_DEFAULTS))
    try:
        if _SETTINGS.exists():
            user = json.loads(_SETTINGS.read_text())
            if isinstance(user.get("chains"), dict):
                cfg["chains"].update(user["chains"])
            if isinstance(user.get("ipfs_gateway"), str):
                cfg["ipfs_gateway"] = user["ipfs_gateway"]
    except (OSError, ValueError):
        pass
    return cfg


def _rpc(chain: str, method: str, params: list) -> dict:
    cfg = settings()
    ch = cfg["chains"].get(chain)
    if not ch:
        raise RuntimeError(f"unknown chain '{chain}'")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode()
    from app import egress_guard
    egress_guard.check(ch["rpc"], why="NFT RPC")
    req = urllib.request.Request(ch["rpc"], data=body,
                                 headers={"Content-Type": "application/json"})
    with net.guarded_urlopen(req, timeout=20) as r:
        out = json.loads(r.read().decode())
    if "error" in out:
        raise RuntimeError(str(out["error"]))
    return out.get("result")


def _call(chain: str, to: str, data: str) -> str:
    return _rpc(chain, "eth_call", [{"to": to, "data": data}, "latest"])


def _ipfs(u: str) -> str:
    gw = settings()["ipfs_gateway"]
    return u.replace("ipfs://", gw) if u.startswith("ipfs://") else u


def token_uri(chain: str, contract: str, token_id: int) -> dict:
    """tokenURI (721) then uri (1155); decode string return."""
    tid = hex(token_id)[2:].rjust(64, "0")
    for sel in ("0xc87b56dd", "0x0e89341c"):  # tokenURI(uint256), uri(uint256)
        try:
            raw = _call(chain, contract, sel + tid)
            if raw and raw != "0x":
                b = bytes.fromhex(raw[2:])
                ln = int.from_bytes(b[32:64], "big")
                uri = b[64:64 + ln].decode("utf-8", "replace")
                if "{id}" in uri:
                    uri = uri.replace("{id}", tid)
                return {"ok": True, "uri": _ipfs(uri)}
        except Exception:
            continue
    return {"ok": False, "error": "no tokenURI/uri readable on that contract"}


def fetch_meta(uri: str) -> dict:
    try:
        from app import egress_guard
        egress_guard.check(uri, why="NFT metadata/IPFS")
        with net.guarded_urlopen(uri, timeout=20) as r:
            meta = json.loads(r.read(512_000).decode("utf-8", "replace"))
        img = meta.get("image") or meta.get("image_url") or ""
        return {"ok": True, "name": str(meta.get("name", ""))[:120],
                "description": str(meta.get("description", ""))[:400],
                "image": _ipfs(img)}
    except Exception as e:
        return {"ok": False, "error": f"metadata fetch failed: {e}"}


def library() -> list:
    try:
        return json.loads(_LIB.read_text()).get("items", [])
    except (OSError, ValueError):
        return []


def add_item(chain: str, contract: str, token_id: int) -> dict:
    from app import sec_tools
    if sec_tools.airgap_on():
        return {"ok": False, "error": "airgap is ON — NFT lookups are off-device"}
    tu = token_uri(chain, contract, token_id)
    if not tu.get("ok"):
        return tu
    meta = fetch_meta(tu["uri"])
    item = {"chain": chain, "contract": contract, "token_id": token_id,
            "uri": tu["uri"], **({k: meta[k] for k in ("name", "description", "image")}
                                  if meta.get("ok") else {})}
    items = library()
    if not any(i["contract"].lower() == contract.lower() and i["token_id"] == token_id
               and i["chain"] == chain for i in items):
        items.append(item)
        _LIB.parent.mkdir(parents=True, exist_ok=True)
        _LIB.write_text(json.dumps({"items": items}, indent=1))
    return {"ok": True, "item": item}


def remove_item(chain: str, contract: str, token_id: int) -> dict:
    items = [i for i in library()
             if not (i["contract"].lower() == contract.lower()
                     and i["token_id"] == token_id and i["chain"] == chain)]
    _LIB.write_text(json.dumps({"items": items}, indent=1))
    return {"ok": True}
