"""
Vault — read-only pubkey wallet tracking + balance cache + hardware-wallet stubs.

Scope for Pass 3 (this delivery):
  WORKING:
    - Bitcoin pubkey/address watching via Blockstream Esplora (free, no API key)
    - Balance cache (last-known balance survives offline)
    - Multi-address tracking under a "wallet" label
    - CoinGecko price feed (free tier, cached hourly)
    - wallet/v1 event emission on cache refresh

  PLACEHOLDER (architecture only, NotImplementedError bodies):
    - Ledger USB connector
    - Trezor USB connector
    - Coldcard SD-card connector

  DEFERRED to Pass 4+:
    - Ethereum / other chains
    - Hardware wallet protocols
    - Self-hosted Bitcoin node (replace Esplora)

Data lives in logbook.db for forensic co-location with the chain that
records every wallet change.

Schema:
  vault_wallets
    id            TEXT PRIMARY KEY   -- short label, operator-chosen
    label         TEXT NOT NULL
    chain         TEXT NOT NULL      -- 'bitcoin', future: 'ethereum'
    wallet_type   TEXT NOT NULL      -- 'watch-only-addresses' | 'watch-only-xpub' | 'hardware-stub'
    notes         TEXT
    created_ts    TEXT NOT NULL

  vault_addresses
    address       TEXT NOT NULL
    wallet_id     TEXT NOT NULL
    chain         TEXT NOT NULL
    PRIMARY KEY (address, wallet_id)

  vault_balances
    address       TEXT PRIMARY KEY
    chain         TEXT NOT NULL
    balance_sat   INTEGER NOT NULL
    tx_count      INTEGER NOT NULL
    last_checked  TEXT NOT NULL
    last_tx_hash  TEXT

  vault_prices
    pair          TEXT PRIMARY KEY   -- 'BTC-USD'
    price_usd     REAL NOT NULL
    fetched_ts    TEXT NOT NULL
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import sqlite3
from datetime import datetime, timezone
from typing import Any

# Optional network dependency.  Loaded at module level so tests can patch
# ``vault.httpx`` cleanly (lazy imports inside async functions are immune to
# unittest.mock.patch.object).  If unavailable in the environment, the network
# paths short-circuit to {"ok": False, "error": "httpx not installed"}.
try:  # pragma: no cover - trivial import shim
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore


# Data sources — sovereignty-respecting (no account required) and free
ESPLORA_BASE = "https://blockstream.info/api"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"

# Caching
PRICE_CACHE_SECONDS = 3600  # refresh hourly


SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.vault_wallets (
    id            TEXT PRIMARY KEY,
    label         TEXT NOT NULL,
    chain         TEXT NOT NULL,
    wallet_type   TEXT NOT NULL,
    notes         TEXT,
    created_ts    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS logbook.vault_addresses (
    address       TEXT NOT NULL,
    wallet_id     TEXT NOT NULL,
    chain         TEXT NOT NULL,
    address_enc   TEXT,
    addr_hmac     TEXT,
    PRIMARY KEY (address, wallet_id)
);
CREATE INDEX IF NOT EXISTS logbook.idx_va_wallet ON vault_addresses(wallet_id);
-- home2k idx_va_hmac is created in init_db() AFTER the ALTER that guarantees
-- the addr_hmac column exists -- creating it here in the bulk schema throws
-- "no such column: addr_hmac" on a pre-home2k DB (table exists without the
-- column), which aborted the shared boot init transaction. (home3a fix.)

CREATE TABLE IF NOT EXISTS logbook.vault_balances (
    address       TEXT PRIMARY KEY,
    chain         TEXT NOT NULL,
    balance_sat   INTEGER NOT NULL DEFAULT 0,
    tx_count      INTEGER NOT NULL DEFAULT 0,
    last_checked  TEXT NOT NULL,
    last_tx_hash  TEXT
);

CREATE TABLE IF NOT EXISTS logbook.vault_prices (
    pair          TEXT PRIMARY KEY,
    price_usd     REAL NOT NULL,
    fetched_ts    TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def init_db(conn: sqlite3.Connection) -> None:
    """Create vault tables. Idempotent."""
    conn.executescript(SCHEMA)
    # home2k/home3a: add encrypted-address columns to pre-existing installs,
    # THEN create the addr_hmac index (only after the column is guaranteed).
    # Each step is individually guarded so a single failure can't abort the
    # shared boot-init transaction (the home2k regression: the index was in
    # the bulk SCHEMA and threw "no such column: addr_hmac" on old DBs).
    try:
        cols = {r[1] for r in conn.execute(
            "PRAGMA logbook.table_info(vault_addresses)").fetchall()}
        if "address_enc" not in cols:
            conn.execute("ALTER TABLE logbook.vault_addresses ADD COLUMN address_enc TEXT")
        if "addr_hmac" not in cols:
            conn.execute("ALTER TABLE logbook.vault_addresses ADD COLUMN addr_hmac TEXT")
        # create the index now that the column exists (idempotent)
        conn.execute("CREATE INDEX IF NOT EXISTS logbook.idx_va_hmac "
                     "ON vault_addresses(addr_hmac)")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# home2k: address encryption-at-rest. Watched addresses are protected vault
# data -- encrypted under a domain-separated key derived from the vault
# master (same discipline as the media blob key). The plaintext address is
# NOT stored; address_enc holds the AES-GCM ciphertext and addr_hmac is a
# non-reversible lookup id for dedup/PRIMARY-KEY use. If the master key is
# unavailable (vault not initialized), we fall back to plaintext storage so
# the watch-only viewer still works -- encryption hardens when the key
# exists, never blocks the feature.
# ---------------------------------------------------------------------------

def _addr_key() -> bytes | None:
    """Domain-separated key for address encryption from the vault master."""
    try:
        from app import secrets_vault
        master_hex = (secrets_vault._get_env_var("SECRETS_MASTER_KEY")
                      or os.environ.get("SECRETS_MASTER_KEY"))
    except Exception:
        master_hex = os.environ.get("SECRETS_MASTER_KEY")
    if not master_hex:
        return None
    try:
        master = bytes.fromhex(master_hex)
    except ValueError:
        return None
    import hmac, hashlib
    return hmac.new(master, b"home-vault-address-v1", hashlib.sha256).digest()


def _addr_hmac(address: str) -> str | None:
    """Non-reversible lookup id for an address (for dedup without plaintext)."""
    key = _addr_key()
    if key is None:
        return None
    import hmac, hashlib
    return hmac.new(key, address.encode("utf-8"), hashlib.sha256).hexdigest()


def _encrypt_address(address: str) -> str | None:
    """AES-GCM encrypt an address under the address key. None if no key."""
    key = _addr_key()
    if key is None:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import secrets as _secrets, base64
        nonce = _secrets.token_bytes(12)
        ct = AESGCM(key).encrypt(nonce, address.encode("utf-8"), b"vault-addr")
        return base64.b64encode(nonce + ct).decode("ascii")
    except Exception:
        return None


def _decrypt_address(blob_b64: str) -> str | None:
    key = _addr_key()
    if key is None or not blob_b64:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import base64
        raw = base64.b64decode(blob_b64)
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(key).decrypt(nonce, ct, b"vault-addr").decode("utf-8")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Wallets — operator-defined collections of watched addresses
# ---------------------------------------------------------------------------

def create_wallet(
    conn: sqlite3.Connection,
    wallet_id: str,
    label: str,
    chain: str = "bitcoin",
    wallet_type: str = "watch-only-addresses",
    notes: str = "",
) -> dict[str, Any]:
    if wallet_type not in (
        "watch-only-addresses", "watch-only-xpub", "hardware-stub"
    ):
        raise ValueError(f"unknown wallet_type: {wallet_type}")
    # home2i: allow every chain the watch-only viewer now supports. This
    # gate was bitcoin-only leftover from Pass-4-era code -- it rejected
    # the ethereum/EVM/solana wallets that the validator + balance refresh
    # already handle, causing "chain 'ethereum' not yet supported" on add.
    supported = {"bitcoin", "solana"} | set(EVM_CHAINS.keys())
    if chain not in supported:
        raise ValueError(
            f"chain {chain!r} not supported. Supported: {sorted(supported)}"
        )
    conn.execute(
        """INSERT OR REPLACE INTO logbook.vault_wallets
           (id, label, chain, wallet_type, notes, created_ts)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (wallet_id, label, chain, wallet_type, notes, _now_iso()),
    )
    _emit_wallet_event("create", wallet_id, label, chain, wallet_type)
    return {"ok": True, "wallet_id": wallet_id}


def add_address(
    conn: sqlite3.Connection,
    wallet_id: str,
    address: str,
    chain: str = "bitcoin",
) -> dict[str, Any]:
    """Add a watched PUBLIC address to a wallet.

    home2g: the input is validated through address_validator, which is
    REJECT-FIRST -- anything shaped like a private key or seed phrase raises
    PrivateKeyRejected before anything is stored. This is Overwatch's
    structural safety property: the field physically cannot take a private
    key. There is no import-private-key path anywhere. The chain is inferred
    from the validated address, not trusted from the caller.
    """
    from app import address_validator
    addr_raw = address.strip()
    if not addr_raw:
        raise ValueError("address required")
    # Safety gate: rejects secrets, classifies public ids. Raises on secret.
    classified = address_validator.classify_address(addr_raw)
    addr = classified["address"]
    chain = classified["chain"]  # inferred, not caller-trusted
    # Ensure wallet exists
    w = conn.execute(
        "SELECT 1 FROM logbook.vault_wallets WHERE id=?", (wallet_id,)
    ).fetchone()
    if w is None:
        raise ValueError(f"wallet {wallet_id!r} does not exist")
    # home2k: encrypt the address at rest under the vault key if available.
    # When encrypted, the `address` column holds the HMAC lookup id (not the
    # plaintext) and `address_enc` holds the ciphertext -- so the plaintext
    # address never lands on disk. Without a key, fall back to plaintext so
    # the watch-only viewer still works.
    enc = _encrypt_address(addr)
    hmac_id = _addr_hmac(addr)
    if enc is not None and hmac_id is not None:
        stored_key = hmac_id
        conn.execute(
            """INSERT OR IGNORE INTO logbook.vault_addresses
               (address, wallet_id, chain, address_enc, addr_hmac)
               VALUES (?, ?, ?, ?, ?)""",
            (hmac_id, wallet_id, chain, enc, hmac_id),
        )
    else:
        stored_key = addr
        conn.execute(
            """INSERT OR IGNORE INTO logbook.vault_addresses
               (address, wallet_id, chain) VALUES (?, ?, ?)""",
            (addr, wallet_id, chain),
        )
    # Initialize a balance row at 0 so the UI shows the address immediately
    conn.execute(
        """INSERT OR IGNORE INTO logbook.vault_balances
           (address, chain, balance_sat, tx_count, last_checked)
           VALUES (?, ?, 0, 0, ?)""",
        (stored_key, chain, _now_iso()),
    )
    _emit_wallet_event("add-address", wallet_id, "", chain, "", address=addr)
    return {"ok": True, "address": addr, "wallet_id": wallet_id}


def list_wallets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM logbook.vault_wallets ORDER BY created_ts DESC"
    ).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            d = {k: r[k] for k in r.keys()}
        else:
            d = {"id": r[0], "label": r[1], "chain": r[2],
                 "wallet_type": r[3], "notes": r[4], "created_ts": r[5]}
        # Attach address count + total balance
        addr_count = conn.execute(
            "SELECT COUNT(*) FROM logbook.vault_addresses WHERE wallet_id=?",
            (d["id"],),
        ).fetchone()[0]
        bal_row = conn.execute(
            "SELECT COALESCE(SUM(b.balance_sat), 0) "
            "FROM logbook.vault_addresses a "
            "JOIN logbook.vault_balances b ON a.address = b.address "
            "WHERE a.wallet_id = ?",
            (d["id"],),
        ).fetchone()
        d["address_count"] = addr_count
        d["total_balance_sat"] = bal_row[0] if bal_row else 0
        out.append(d)
    return out


def list_addresses(
    conn: sqlite3.Connection, wallet_id: str
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT a.address, a.chain, b.balance_sat, b.tx_count,
                  b.last_checked, b.last_tx_hash, a.address_enc
           FROM logbook.vault_addresses a
           LEFT JOIN logbook.vault_balances b ON a.address = b.address
           WHERE a.wallet_id = ?
           ORDER BY a.address""",
        (wallet_id,),
    ).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            d = {k: r[k] for k in r.keys()}
        else:
            d = {"address": r[0], "chain": r[1],
                 "balance_sat": r[2] or 0, "tx_count": r[3] or 0,
                 "last_checked": r[4], "last_tx_hash": r[5], "address_enc": r[6]}
        # home2k: if encrypted, the stored `address` is the HMAC lookup id;
        # decrypt for display, and expose the lookup id separately so the
        # caller can refresh balances against the same key.
        enc = d.get("address_enc")
        if enc:
            plain = _decrypt_address(enc)
            d["lookup_id"] = d["address"]      # the hmac, used as balance key
            d["address"] = plain or "(encrypted; vault key unavailable)"
            d["encrypted"] = True
        else:
            d["lookup_id"] = d["address"]
            d["encrypted"] = False
        d.pop("address_enc", None)
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Balance refresh via Esplora — async, network-graceful
# ---------------------------------------------------------------------------

async def refresh_address(
    address: str,
    chain: str = "bitcoin",
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Fetch current balance for a watched address. Multi-chain (home2g).

    Routes to the chain's known public endpoint (no-surprise-egress):
      - bitcoin:  Blockstream Esplora
      - ethereum: configured EVM RPC (eth_getBalance)
      - solana:   configured Solana RPC (getBalance)

    Per Overwatch: displaying a balance is an outbound call revealing the
    address is yours, so it uses a KNOWN endpoint, never an SDK that reaches
    for whatever. Balance lookup is opt-in per refresh; an address can be
    stored + displayed as your own ledger without ever calling out.

    home1q: no connection held across the network await.
    """
    if chain == "bitcoin":
        return await _refresh_btc(address)
    if chain in EVM_CHAINS:
        return await _refresh_evm(address, chain)
    if chain == "ethereum":
        return await _refresh_evm(address, "ethereum")
    if chain == "solana":
        return await _refresh_solana(address)
    return {"ok": False, "error": f"chain {chain!r} balance lookup not supported"}


async def evm_balances_all_chains(address: str) -> dict:
    """home2h: check one 0x address across ALL configured EVM chains
    (Ethereum, Polygon, Arbitrum, Base, Optimism). Returns per-chain
    native balances. Each is a known-endpoint call."""
    import asyncio as _aio
    results = {}
    async def one(cn):
        r = await _refresh_evm(address, cn)
        results[cn] = r
    await _aio.gather(*(one(cn) for cn in EVM_CHAINS), return_exceptions=True)
    return {"ok": True, "address": address, "chains": results}


# Known, configured endpoints (no-surprise-egress). Public, no key.
EVM_RPC = "https://eth.llamarpc.com"
SOLANA_RPC = "https://api.mainnet-beta.solana.com"


def _balance_key(address: str) -> str:
    """home2k: the key a balance row is stored under for `address`.

    Resolves against what's ACTUALLY on disk: if a row exists whose
    addr_hmac matches this address (encrypted-at-rest), balances key off
    that HMAC so the address<->balance JOIN matches. Otherwise (plaintext
    storage, or address not yet known) key off the plaintext address.
    This is robust to the mixed case where some addresses were added
    before the vault key existed.
    """
    hm = _addr_hmac(address)
    if hm is not None:
        try:
            from app import db as _db
            with _db.connect() as c:
                row = c.execute(
                    "SELECT 1 FROM logbook.vault_addresses WHERE addr_hmac=? LIMIT 1",
                    (hm,)).fetchone()
                if row is not None:
                    return hm
        except Exception:
            pass
    return address

# home2h: EVM L2s share the 0x address format -- one watched address can be
# checked across all of them. Each maps to a known public RPC + native unit.
EVM_CHAINS = {
    "ethereum": {"rpc": "https://eth.llamarpc.com",      "unit": "ETH",   "name": "Ethereum"},
    "polygon":  {"rpc": "https://polygon.llamarpc.com",  "unit": "POL",   "name": "Polygon"},
    "arbitrum": {"rpc": "https://arbitrum.llamarpc.com", "unit": "ETH",   "name": "Arbitrum"},
    "base":     {"rpc": "https://base.llamarpc.com",     "unit": "ETH",   "name": "Base"},
    "optimism": {"rpc": "https://optimism.llamarpc.com", "unit": "ETH",   "name": "Optimism"},
}

# home2m: USDC token contracts per chain. finmath/x402 revenue lands as USDC
# (typically on Base), which is an ERC-20 -- native eth_getBalance won't show
# it. We read the USDC balanceOf so the receiving address's revenue is
# viewable. All USDC are 6 decimals.
USDC_CONTRACTS = {
    "ethereum": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
    "polygon":  "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",
    "arbitrum": "0xaf88d065e77c8cc2239327c5edb3a432268e5831",
    "base":     "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "optimism": "0x0b2c639c533813f4aa9d7837caf62653d097ff85",
}
_ERC20_DECIMALS_USDC = 6
# balanceOf(address) selector = 0x70a08231
_BALANCEOF_SELECTOR = "0x70a08231"


async def _refresh_btc(address: str) -> dict[str, Any]:
    from app import db as _db
    if httpx is None:
        return {"ok": False, "error": "httpx not installed"}
    bkey = _balance_key(address)
    url = f"{ESPLORA_BASE}/address/{address}"
    try:
        async with guarded_async_client(timeout=10.0) as client:
            r = await client.get(url)
            if r.status_code != 200:
                return {"ok": False, "error": f"esplora http {r.status_code}"}
            data = r.json()
    except Exception as exc:
        with _db.connect() as c:
            c.execute("UPDATE logbook.vault_balances SET last_checked=? WHERE address=?",
                      (_now_iso(), bkey))
            c.commit()
        return {"ok": False, "error": f"network: {exc}"[:200], "cached": True}
    cs = data.get("chain_stats", {}); ms = data.get("mempool_stats", {})
    bal = (cs.get("funded_txo_sum", 0) - cs.get("spent_txo_sum", 0)
           + ms.get("funded_txo_sum", 0) - ms.get("spent_txo_sum", 0))
    txc = cs.get("tx_count", 0) + ms.get("tx_count", 0)
    with _db.connect() as c:
        c.execute(
            """INSERT OR REPLACE INTO logbook.vault_balances
               (address, chain, balance_sat, tx_count, last_checked, last_tx_hash)
               VALUES (?, 'bitcoin', ?, ?, ?,
                  (SELECT last_tx_hash FROM logbook.vault_balances WHERE address=?))""",
            (bkey, bal, txc, _now_iso(), bkey))
        c.commit()
    _emit_wallet_event("refresh", "", "", "bitcoin", "", address=address, balance_sat=bal)
    return {"ok": True, "address": address, "chain": "bitcoin",
            "balance_sat": bal, "balance": bal / 1e8, "unit": "BTC",
            "tx_count": txc, "last_checked": _now_iso()}


async def _read_usdc(client, rpc: str, chain: str, address: str) -> float | None:
    """home2m: read the USDC ERC-20 balanceOf for an address on a chain.
    Returns USDC amount (6-decimals normalized) or None on failure. This is
    what shows finmath/x402 revenue, which lands as USDC not native token."""
    contract = USDC_CONTRACTS.get(chain)
    if not contract:
        return None
    # eth_call balanceOf(address): selector + 32-byte left-padded address
    addr_arg = address.lower().replace("0x", "").rjust(64, "0")
    data_field = _BALANCEOF_SELECTOR + addr_arg
    try:
        r = await client.post(rpc, json={
            "jsonrpc": "2.0", "id": 1, "method": "eth_call",
            "params": [{"to": contract, "data": data_field}, "latest"]})
        d = r.json()
        if "result" not in d or d["result"] in ("0x", "", None):
            return 0.0
        raw = int(d["result"], 16)
        return raw / (10 ** _ERC20_DECIMALS_USDC)
    except Exception:
        return None


async def _refresh_evm(address: str, chain: str = "ethereum") -> dict[str, Any]:
    """Native-token + USDC balance via a known public EVM RPC.
    home2h: chain-aware. home2m: also reads USDC (finmath revenue token)."""
    from app import db as _db
    if httpx is None:
        return {"ok": False, "error": "httpx not installed"}
    cfg = EVM_CHAINS.get(chain, EVM_CHAINS["ethereum"])
    rpc, unit = cfg["rpc"], cfg["unit"]
    bkey = _balance_key(address)
    try:
        async with guarded_async_client(timeout=10.0) as client:
            r = await client.post(rpc, json={
                "jsonrpc": "2.0", "id": 1, "method": "eth_getBalance",
                "params": [address, "latest"]})
            data = r.json()
            wei = int(data["result"], 16)
            usdc = await _read_usdc(client, rpc, chain, address)
    except Exception as exc:
        return {"ok": False, "chain": chain, "error": f"evm rpc: {exc}"[:200]}
    native = wei / 1e18
    gwei = int(wei // 10**9)
    with _db.connect() as c:
        c.execute(
            """INSERT OR REPLACE INTO logbook.vault_balances
               (address, chain, balance_sat, tx_count, last_checked)
               VALUES (?, ?, ?, 0, ?)""",
            (bkey, chain, gwei, _now_iso()))
        c.commit()
    _emit_wallet_event("refresh", "", "", chain, "", address=address, balance_sat=gwei)
    out = {"ok": True, "address": address, "chain": chain,
           "balance": round(native, 6), "unit": unit, "last_checked": _now_iso()}
    if usdc is not None:
        out["usdc"] = round(usdc, 2)
    return out


# home2l: public Solana RPCs. The Solana-Labs endpoint
# (api.mainnet-beta.solana.com) rate-limits unauthenticated requests hard
# and frequently 403/429s -- the cause of "Solana doesn't work." Try a few
# known public RPCs in order; first that answers wins.
SOLANA_RPCS = [
    "https://api.mainnet-beta.solana.com",
    "https://solana-rpc.publicnode.com",
    "https://solana.drpc.org",
]


async def _refresh_solana(address: str) -> dict[str, Any]:
    """SOL balance via a known public Solana RPC (getBalance).
    home2l: tries multiple public RPCs, checks status, and surfaces RPC
    error payloads clearly instead of crashing on a missing 'result'."""
    from app import db as _db
    if httpx is None:
        return {"ok": False, "error": "httpx not installed"}
    last_err = "no RPC answered"
    lamports = None
    for rpc in SOLANA_RPCS:
        try:
            async with guarded_async_client(timeout=10.0) as client:
                r = await client.post(rpc, json={
                    "jsonrpc": "2.0", "id": 1, "method": "getBalance",
                    "params": [address]})
            if r.status_code != 200:
                last_err = f"{rpc.split('//')[1].split('/')[0]} http {r.status_code}"
                continue
            data = r.json()
            if "error" in data:
                last_err = f"rpc error: {str(data['error'])[:80]}"
                continue
            result = data.get("result")
            if not isinstance(result, dict) or "value" not in result:
                last_err = "unexpected rpc response shape"
                continue
            lamports = int(result["value"])
            break
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"[:120]
            continue
    if lamports is None:
        return {"ok": False, "chain": "solana", "error": f"solana rpc: {last_err}"}
    sol = lamports / 1e9
    bkey = _balance_key(address)
    with _db.connect() as c:
        c.execute(
            """INSERT OR REPLACE INTO logbook.vault_balances
               (address, chain, balance_sat, tx_count, last_checked)
               VALUES (?, 'solana', ?, 0, ?)""",
            (bkey, lamports, _now_iso()))
        c.commit()
    _emit_wallet_event("refresh", "", "", "solana", "", address=address, balance_sat=lamports)
    return {"ok": True, "address": address, "chain": "solana",
            "balance": round(sol, 6), "unit": "SOL", "last_checked": _now_iso()}



async def refresh_wallet(
    wallet_id: str, conn: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Refresh every address in a wallet. Returns per-address results.

    home1q: reads the address list in a short-lived connection, then
    awaits each refresh_address WITHOUT holding a connection (each
    refresh_address manages its own). No connection spans an await.
    """
    from app import db as _db
    with _db.connect() as c:
        addrs = list_addresses(c, wallet_id)
    results = []
    for a in addrs:
        r = await refresh_address(a["address"], a["chain"])
        results.append({"address": a["address"], **r})
    return {"ok": True, "wallet_id": wallet_id, "results": results}


# ---------------------------------------------------------------------------
# Price feed — CoinGecko free tier, cached
# ---------------------------------------------------------------------------

async def fetch_btc_price(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Return current BTC-USD price. Cached PRICE_CACHE_SECONDS.

    home1q: no longer holds a connection across the network await. The
    optional `conn` parameter is retained for backward-compat with any
    caller that still passes one, but it is NOT used to span the await
    -- cache read and cache write each use their own short-lived
    connection via db.connect(). This removes the home1m bug-class
    pattern (connection held across `await client.get(...)`).
    """
    from app import db as _db

    # Phase 1: cache read in a short-lived connection
    cached_row = None
    with _db.connect() as c:
        row = c.execute(
            "SELECT price_usd, fetched_ts FROM logbook.vault_prices WHERE pair=?",
            ("BTC-USD",),
        ).fetchone()
        if row is not None:
            cached_row = {
                "price_usd": row[0] if not hasattr(row, "keys") else row["price_usd"],
                "fetched_ts": row[1] if not hasattr(row, "keys") else row["fetched_ts"],
            }

    if cached_row is not None:
        try:
            fetched_ts = datetime.fromisoformat(cached_row["fetched_ts"]).timestamp()
            if _now_ts() - fetched_ts < PRICE_CACHE_SECONDS:
                return {
                    "ok": True, "pair": "BTC-USD",
                    "price_usd": cached_row["price_usd"],
                    "cached": True,
                }
        except Exception:
            pass

    if httpx is None:
        return {"ok": False, "error": "httpx not installed"}
    url = f"{COINGECKO_BASE}/simple/price?ids=bitcoin&vs_currencies=usd"

    # Phase 2: network with NO connection held
    try:
        async with guarded_async_client(timeout=httpx.Timeout(3.0, connect=2.0)) as client:
            r = await client.get(url)
            if r.status_code != 200:
                return {"ok": False, "error": f"coingecko http {r.status_code}"}
            data = r.json()
            price = float(data["bitcoin"]["usd"])
    except Exception as exc:
        # Network failed; serve stale cache if we have it
        if cached_row is not None:
            return {
                "ok": True, "pair": "BTC-USD",
                "price_usd": cached_row["price_usd"],
                "cached": True, "stale": True,
            }
        return {"ok": False, "error": f"network: {exc}"[:200]}

    # Phase 3: cache write in a fresh short-lived connection
    with _db.connect() as c:
        c.execute(
            """INSERT OR REPLACE INTO logbook.vault_prices
               (pair, price_usd, fetched_ts) VALUES (?, ?, ?)""",
            ("BTC-USD", price, _now_iso()),
        )
        c.commit()
    return {"ok": True, "pair": "BTC-USD", "price_usd": price, "cached": False}


# ---------------------------------------------------------------------------
# Hardware wallet placeholders — Pass 4 implements
# ---------------------------------------------------------------------------

class HardwareWalletNotImplementedError(NotImplementedError):
    """Raised by hardware wallet stubs until Pass 4 implements them."""


def ledger_connect() -> Any:
    """Pass 4: USB HID connection to a Ledger device via ledgerblue."""
    raise HardwareWalletNotImplementedError(
        "Ledger support lands in Pass 4. The architecture stub exists "
        "so the rest of the vault layer is ready when the integration arrives."
    )


def trezor_connect() -> Any:
    """Pass 4: USB connection via the trezor python library."""
    raise HardwareWalletNotImplementedError(
        "Trezor support lands in Pass 4."
    )


def coldcard_connect() -> Any:
    """Pass 4: SD-card workflow with the ckcc CLI tool."""
    raise HardwareWalletNotImplementedError(
        "Coldcard support lands in Pass 4. Note: Coldcard's PSBT-over-SD "
        "workflow means there's never any USB connection — the integration "
        "is offline-by-design and aligns naturally with HOME's sovereignty."
    )


# ---------------------------------------------------------------------------
# Event emission
# ---------------------------------------------------------------------------

def _emit_wallet_event(
    action: str, wallet_id: str, label: str, chain: str, wallet_type: str,
    address: str = "", balance_sat: int = 0,
) -> None:
    """Emit wallet/v1 to the chain. Best-effort."""
    try:
        from app import ops_chain
        payload: dict[str, Any] = {"action": action, "chain": chain}
        if wallet_id:
            payload["wallet_id"] = wallet_id
        if label:
            payload["label"] = label
        if wallet_type:
            payload["wallet_type"] = wallet_type
        if address:
            payload["address"] = address
        if balance_sat:
            payload["balance_sat"] = balance_sat
        ops_chain.emit("wallet/v1", payload)
    except Exception:
        pass
