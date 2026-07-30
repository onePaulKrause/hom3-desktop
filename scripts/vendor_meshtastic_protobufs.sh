#!/usr/bin/env bash
# vendor_meshtastic_protobufs.sh -- generate the vendored protobufs + wheels
# that make the LoRa link real. Run ONCE per dev machine (and re-run to bump
# the pinned tag). NOT run in CI/build-agent; it needs network + protoc.
#
# What it does:
#   1. Pins meshtastic/protobufs at TAG (edit below or pass as $1).
#   2. Generates mesh/portnums/config/module_config _pb2.py into
#      app/mesh_vendor/meshtastic/ with a protobuf runtime that MATCHES the
#      protoc major line (checked -- refuses on mismatch).
#   3. Records the tag in app/mesh_vendor/VENDORED_TAG and the README.
#   4. Downloads pyserial + protobuf wheels for this platform into the
#      wheelhouse so offline install carries them.
#
# Lean-stack ruling: pyserial + vendored protobufs ONLY. This script does NOT
# install the `meshtastic` package.
set -euo pipefail

# --- D3: the pinned protobuf source tag + supported firmware line ----------
# Set these to the release your Heltec firmware matches. Left as the current
# stable at build time; bump deliberately and record what HIL confirmed.
TAG="${1:-}"                        # REQUIRED: meshtastic/protobufs tag
if [ -z "$TAG" ]; then
  echo "ERROR: pass the protobuf tag explicitly, e.g."
  echo "  bash scripts/vendor_meshtastic_protobufs.sh v2.5.15"
  echo "Pin it to the line your radio firmware runs, so what ships equals"
  echo "what was tested. Tags: https://github.com/meshtastic/protobufs/tags"
  exit 1
fi
PROTOBUF_RUNTIME="5.28.3"           # MUST match protoc major (see check)
PYSERIAL="3.5"

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VENDOR="$HERE/app/mesh_vendor/meshtastic"
WHEELHOUSE="${WHEELHOUSE:-$HERE/wheelhouse}"

echo "==> vendoring meshtastic protobufs @ $TAG"

# 1. protoc present?
if ! command -v protoc >/dev/null 2>&1; then
  echo "ERROR: protoc not found. Install the Protocol Buffers compiler:"
  echo "  macOS:  brew install protobuf"
  echo "  Debian: sudo apt install -y protobuf-compiler"
  echo "  (protoc major line must match protobuf runtime $PROTOBUF_RUNTIME)"
  exit 1
fi

# 2. protoc <-> runtime major match (protobuf 5.x <-> protoc 28.x etc.)
PROTOC_VER="$(protoc --version | awk '{print $2}')"
echo "    protoc $PROTOC_VER, runtime target $PROTOBUF_RUNTIME"
PROTOC_MAJOR="${PROTOC_VER%%.*}"
RUNTIME_MAJOR="${PROTOBUF_RUNTIME%%.*}"
# protobuf runtime 5.x pairs with protoc 25.x-28.x; guard the common mistake
if [ "$PROTOC_MAJOR" -lt 25 ] && [ "$RUNTIME_MAJOR" -ge 5 ]; then
  echo "ERROR: protoc $PROTOC_VER too old for protobuf $PROTOBUF_RUNTIME runtime."
  echo "Upgrade protoc, or pin a matching runtime. Refusing to generate a"
  echo "version-skewed _pb2 that fails at import."
  exit 1
fi

# 3. fetch the pinned source
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "==> cloning meshtastic/protobufs @ $TAG"
git clone --depth 1 --branch "$TAG" \
  https://github.com/meshtastic/protobufs "$TMP/protobufs"

# 4. generate only the modules we decode (+ transitive imports they need)
mkdir -p "$VENDOR"
touch "$HERE/app/mesh_vendor/__init__.py" "$VENDOR/../__init__.py" \
      "$VENDOR/__init__.py" 2>/dev/null || true
pushd "$TMP/protobufs" >/dev/null
# generate the whole meshtastic/ package to satisfy cross-imports, then keep
# it -- the tree is small and self-consistent this way.
protoc --python_out="$VENDOR/.." meshtastic/*.proto
popd >/dev/null

# 5. record the tag
echo "$TAG" > "$HERE/app/mesh_vendor/VENDORED_TAG"
echo "    wrote app/mesh_vendor/VENDORED_TAG ($TAG)"

# 6. wheels for offline install (this platform)
echo "==> downloading pyserial + protobuf wheels into $WHEELHOUSE"
mkdir -p "$WHEELHOUSE"
python3 -m pip download "pyserial==$PYSERIAL" "protobuf==$PROTOBUF_RUNTIME" \
  -d "$WHEELHOUSE" --only-binary=:all: || {
    echo "WARN: wheel download hit a snag; re-run or fetch manually. The"
    echo "generated _pb2 files are already in place."
  }

# 7. sanity import
echo "==> verifying the generated protobufs import"
cd "$HERE"
python3 - <<'PY'
try:
    from app.mesh_vendor.meshtastic import mesh_pb2, portnums_pb2
    _ = mesh_pb2.ToRadio(); _ = portnums_pb2.PRIVATE_APP
    print("    OK: mesh_pb2 + portnums_pb2 import and construct")
except Exception as e:
    raise SystemExit("FAILED to import generated protobufs: %s" % e)
PY

echo ""
echo "DONE. Vendored @ $TAG. Add pyserial==$PYSERIAL and protobuf==$PROTOBUF_RUNTIME"
echo "to requirements.txt (offline-first platforms) if not already present,"
echo "then connect your radio: Comms -> Radio -> Connect."
echo "Record the firmware version + this tag in the bench log after HIL."
echo "RESTART HOM3 -- the running process cached the old (absent) import"
echo "result and cannot see the link until it restarts."
