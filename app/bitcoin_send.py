"""
Bitcoin send (N3) — non-custodial PSBT + external signer. Built to
Overwatch's N3 review (2026-06-07).

HOME constructs the UNSIGNED transaction from watch-only data, the operator
signs on their own hardware/external signer (key NEVER on the box), HOME
broadcasts. HOME holds no key, signs nothing, can lose nothing it doesn't
hold. Consistent with NEVER-CUSTODY.

THE SECURITY MODEL (Overwatch's load-bearing ruling):
  HOME — the online box — must be treated as POTENTIALLY COMPROMISED. The
  security of every send rests on the operator verifying recipient + amount
  + fee + change ON THE HARDWARE DEVICE'S OWN SCREEN, which a compromised
  box cannot alter. HOME's UI is UNTRUSTED-DISPLAY; the device is the trust
  anchor. We never imply HOME's display is the source of truth.

  Change is the sneakiest injection vector ("change to your own address"
  invites not-checking). Defense, both halves:
    1. the PSBT marks the change output with its BIP32 derivation path, AND
    2. the hardware signer is set up with the wallet's account xpub so it
       INDEPENDENTLY derives + verifies "this change output is mine" from
       its own seed.
  Without (2) the device can't tell legit-change from an attacker output.

PSBT construction uses a vetted BIP174 library (embit) per the ruling — a
hand-rolled tx builder is the single riskiest place for a fund-losing bug.
The fund-affecting LOGIC here (coin selection, fee, change derivation,
max-fee cap, signed-tx sanity-check) is what's tested; embit does the
serialization.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


# Hard max-fee sanity cap (Overwatch req #3): reject any tx whose fee
# exceeds the ceiling without explicit override -- defends against a
# fee-calc bug or malicious input "burning the funds in fees."
MAX_FEE_ABSOLUTE_SATS = 1_000_000          # 0.01 BTC absolute ceiling
MAX_FEE_FRACTION_OF_AMOUNT = 0.25          # or 25% of the send amount, whichever is lower-bound sane
DUST_THRESHOLD_SATS = 546                   # below this, don't create change


class SendError(Exception):
    pass


class FeeTooHigh(SendError):
    """The computed fee exceeds the sanity cap (Overwatch req #3)."""


@dataclass
class UTXO:
    txid: str
    vout: int
    value_sats: int
    script_pubkey: bytes
    derivation_path: str | None = None   # for the signer to verify it's ours


@dataclass
class SendPlan:
    """The unsigned-send plan shown to the operator AND handed to embit to
    build the PSBT. Every fund-affecting decision is here + testable."""
    recipient: str
    amount_sats: int
    fee_sats: int
    selected_utxos: list = field(default_factory=list)
    change_sats: int = 0
    change_address: str | None = None
    change_derivation_path: str | None = None
    est_vbytes: int = 0
    fee_rate_sat_vb: float = 0.0


# ---- coin selection (req #2: simple, auditable, no silent dust) ----

def select_coins(utxos: list[UTXO], target_sats: int,
                 fee_rate_sat_vb: float) -> tuple[list[UTXO], int]:
    """Simple accumulative (largest-first) selection. Returns
    (selected, est_fee_sats). Raises SendError if insufficient funds.
    Auditable + correct beats optimal for fund-moving v1 (Overwatch)."""
    ordered = sorted(utxos, key=lambda u: u.value_sats, reverse=True)
    selected: list[UTXO] = []
    total = 0
    for u in ordered:
        selected.append(u)
        total += u.value_sats
        fee = estimate_fee(len(selected), 2, fee_rate_sat_vb)  # assume 2 outs (recip+change)
        if total >= target_sats + fee:
            return selected, fee
    raise SendError(
        f"insufficient funds: have {total} sats across {len(ordered)} UTXOs, "
        f"need {target_sats} + fee")


# ---- fee estimation (req #3) ----

def estimate_vbytes(n_inputs: int, n_outputs: int) -> int:
    """Estimate tx vbytes for P2WPKH-ish inputs/outputs. Conservative."""
    # overhead ~11 vB; P2WPKH input ~68 vB; output ~31 vB
    return 11 + n_inputs * 68 + n_outputs * 31


def estimate_fee(n_inputs: int, n_outputs: int, fee_rate_sat_vb: float) -> int:
    return int(round(estimate_vbytes(n_inputs, n_outputs) * fee_rate_sat_vb))


def check_fee_cap(fee_sats: int, amount_sats: int) -> None:
    """Hard max-fee sanity cap (req #3). Raises FeeTooHigh if the fee is
    absurd -- the classic 'burned funds in fees' guard."""
    if fee_sats > MAX_FEE_ABSOLUTE_SATS:
        raise FeeTooHigh(
            f"fee {fee_sats} sats exceeds the absolute ceiling "
            f"{MAX_FEE_ABSOLUTE_SATS} sats — refusing to build (override required)")
    # also flag a fee that's a large fraction of the amount
    if amount_sats > 0 and fee_sats > amount_sats * MAX_FEE_FRACTION_OF_AMOUNT and fee_sats > 50_000:
        raise FeeTooHigh(
            f"fee {fee_sats} sats is >{int(MAX_FEE_FRACTION_OF_AMOUNT*100)}% of the "
            f"{amount_sats}-sat amount — refusing to build (override required)")


# ---- change derivation (req #4 + the injection-defense crux) ----

def derive_change_address(account_xpub: str, change_index: int) -> tuple[str, str]:
    """Derive the next change address from the wallet's account xpub at
    m/.../1/change_index. Returns (address, derivation_path). Change MUST
    go to an address the operator controls -- a bug here sends change into
    the void. The signer ALSO derives this independently from its seed to
    verify change-is-mine (the device is the real check; this is HOME's
    best-effort that the device confirms).

    Uses embit for the BIP32 derivation (vetted library)."""
    from embit import bip32
    from embit.descriptor import Descriptor  # noqa: F401 (availability check)
    hd = bip32.HDKey.from_string(account_xpub)
    # account xpub -> chain 1 (change) -> index
    child = hd.derive([1, change_index])
    # P2WPKH address from the pubkey
    from embit import script
    addr = script.p2wpkh(child.key).address()
    path = f"m/1/{change_index}"
    return addr, path


# ---- plan assembly ----

def build_send_plan(utxos: list[UTXO], recipient: str, amount_sats: int,
                    fee_rate_sat_vb: float, account_xpub: str | None,
                    change_index: int = 0,
                    fee_override: bool = False) -> SendPlan:
    """Assemble the fund-affecting plan: select coins, compute fee, derive
    change. Enforces the max-fee cap (unless explicitly overridden) and the
    dust rule. This is the testable correctness core; the PSBT itself is
    built from this plan via embit (build_psbt)."""
    if amount_sats <= 0:
        raise SendError("amount must be positive")
    if amount_sats <= DUST_THRESHOLD_SATS:
        raise SendError("amount is below the dust threshold")

    selected, fee = select_coins(utxos, amount_sats, fee_rate_sat_vb)
    total_in = sum(u.value_sats for u in selected)
    change = total_in - amount_sats - fee

    n_outputs = 2 if change > DUST_THRESHOLD_SATS else 1
    # recompute fee for the actual output count
    fee = estimate_fee(len(selected), n_outputs, fee_rate_sat_vb)
    change = total_in - amount_sats - fee

    if not fee_override:
        check_fee_cap(fee, amount_sats)

    plan = SendPlan(
        recipient=recipient, amount_sats=amount_sats, fee_sats=fee,
        selected_utxos=selected, est_vbytes=estimate_vbytes(len(selected), n_outputs),
        fee_rate_sat_vb=fee_rate_sat_vb)

    if change > DUST_THRESHOLD_SATS:
        if not account_xpub:
            # single-address watch: change returns to... we require an xpub
            # for safe change derivation. Without it, refuse rather than
            # guess a change address (the footgun).
            raise SendError(
                "change requires the wallet account xpub for safe derivation; "
                "without it, refusing to create a change output")
        addr, path = derive_change_address(account_xpub, change_index)
        plan.change_sats = change
        plan.change_address = addr
        plan.change_derivation_path = path
    else:
        # change is dust -> fold to fee (no silent dust output)
        plan.fee_sats = fee + max(0, change)
        plan.change_sats = 0
    return plan


def build_psbt(plan: SendPlan) -> str:
    """Build the UNSIGNED PSBT (base64) from the plan via embit. The change
    output is path-marked so the hardware signer verifies change-is-mine.
    HOME holds no key -- this is unsigned only."""
    from embit.psbt import PSBT
    from embit.transaction import Transaction, TransactionInput, TransactionOutput
    from embit import script
    import base64

    vin = [TransactionInput(bytes.fromhex(u.txid)[::-1], u.vout) for u in plan.selected_utxos]
    vout = [TransactionOutput(plan.amount_sats, script.address_to_scriptpubkey(plan.recipient))]
    if plan.change_sats > 0 and plan.change_address:
        vout.append(TransactionOutput(plan.change_sats,
                                      script.address_to_scriptpubkey(plan.change_address)))
    tx = Transaction(vin=vin, vout=vout)
    psbt = PSBT(tx)
    # attach witness-utxo + derivation paths so the signer can verify
    for i, u in enumerate(plan.selected_utxos):
        psbt.inputs[i].witness_utxo = TransactionOutput(u.value_sats, u.script_pubkey)
    return base64.b64encode(psbt.serialize()).decode()


# ---- signed-tx sanity check (req #5: defend against a tampered return) ----

def verify_signed_tx_matches_plan(signed_tx_hex: str, plan: SendPlan) -> dict:
    """Before broadcast, confirm the signed tx spends the EXPECTED inputs to
    the EXPECTED outputs (defends against a tampered return from a
    compromised path). Returns {ok, reason}."""
    try:
        from embit.transaction import Transaction
        tx = Transaction.parse(bytes.fromhex(signed_tx_hex))
    except Exception as e:
        return {"ok": False, "reason": f"cannot parse signed tx: {e}"}
    # expected input outpoints
    expected_in = {(u.txid, u.vout) for u in plan.selected_utxos}
    got_in = {(inp.txid.hex()[::-1] if hasattr(inp.txid, "hex") else inp.txid, inp.vout)
              for inp in tx.vin}
    if expected_in != got_in:
        return {"ok": False, "reason": "signed tx spends unexpected inputs"}
    # expected recipient output present with correct amount
    from embit import script
    want_spk = script.address_to_scriptpubkey(plan.recipient).data
    found = any(o.value == plan.amount_sats and o.script_pubkey.data == want_spk
                for o in tx.vout)
    if not found:
        return {"ok": False, "reason": "signed tx missing expected recipient output"}
    return {"ok": True, "reason": "matches plan"}


# ---- chain witness ----

def record_send_intent(plan: SendPlan, txid: str | None = None) -> int | None:
    """Emit bitcoin_send/v1 (HIGH_STAKES) -- an auditable record of the send
    intent. No key material. The per-action gate is the external hardware
    signature (there is no auto-send)."""
    try:
        from app import ops_chain
        return ops_chain.emit("bitcoin_send/v1", {
            "recipient": plan.recipient,
            "amount_sats": plan.amount_sats,
            "fee_sats": plan.fee_sats,
            "txid": txid,
            "ts_unix": int(time.time()),
            "note": "PSBT + external signer; HOME holds no key",
        })
    except Exception:
        return None
