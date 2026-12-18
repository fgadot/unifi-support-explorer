#!/usr/bin/env bash
# UniFi Support Explorer installer (macOS / Linux)
#
#   curl -fsSL https://raw.githubusercontent.com/fgadot/unifi-support-explorer/main/install.sh | bash
#   ... | bash -s -- v1.0.0        install a specific release
#   ... | bash -s -- --uninstall   remove the app (indexes in the cache folder are kept)
#
# Installs into ~/.local/share/unifi-support-explorer and adds the `usx` command to ~/.local/bin.
# The app can then update itself from GitHub releases (see the Updates page).
set -euo pipefail

REPO="${USX_REPO:-fgadot/unifi-support-explorer}"
ROOT="${USX_HOME:-$HOME/.local/share/unifi-support-explorer}"
BIN_DIR="${USX_BIN:-$HOME/.local/bin}"
API="${USX_UPDATE_API:-https://api.github.com}"
WANT="${1:-latest}"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

if [ "$WANT" = "--uninstall" ]; then
  rm -rf "$ROOT" "$BIN_DIR/usx"
  bold "UniFi Support Explorer removed."
  echo "Search indexes are kept in your cache folder; delete them from the Bundles page first if you want them gone."
  exit 0
fi

command -v curl >/dev/null || die "curl is required"
command -v tar >/dev/null || die "tar is required"

# ---- a Python 3.10+ with SQLite full-text search
PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  p="$(command -v "$c" 2>/dev/null || true)"
  [ -n "$p" ] || continue
  if "$p" - <<'EOF' 2>/dev/null; then PY="$p"; break; fi
import sqlite3, sys
assert sys.version_info >= (3, 10)
sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')
EOF
done
if [ -z "$PY" ]; then
  die "Python 3.10 or newer is needed (with SQLite FTS5). On macOS: brew install python  — or get it from python.org."
fi
echo "Using $("$PY" --version) at $PY"

# ---- which release
if [ "$WANT" = "latest" ]; then URL="$API/repos/$REPO/releases/latest"; else URL="$API/repos/$REPO/releases/tags/$WANT"; fi
JSON="$(curl -fsSL -H 'Accept: application/vnd.github+json' "$URL")" || die "could not reach GitHub ($URL)"
read -r TAG ASSET SHA_URL < <(printf '%s' "$JSON" | "$PY" -c '
import json, sys
d = json.load(sys.stdin); tag = d["tag_name"]; a = s = ""
for x in d.get("assets", []):
    if x["name"] == f"unifi-support-explorer-{tag}.tar.gz": a = x["browser_download_url"]
    if x["name"] == f"unifi-support-explorer-{tag}.tar.gz.sha256": s = x["browser_download_url"]
print(tag, a or d["tarball_url"], s or "-")')
bold "Installing UniFi Support Explorer $TAG"

# ---- download + verify + unpack
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsSL "$ASSET" -o "$TMP/release.tar.gz" || die "download failed: $ASSET"
if [ "$SHA_URL" != "-" ]; then
  curl -fsSL "$SHA_URL" -o "$TMP/release.sha256" || die "checksum download failed"
  "$PY" - "$TMP/release.tar.gz" "$TMP/release.sha256" <<'EOF' || die "checksum mismatch — download corrupted or tampered with"
import hashlib, sys
want = open(sys.argv[2]).read().split()[0].lower()
got = hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest()
sys.exit(0 if want == got else 1)
EOF
  echo "Checksum verified."
fi
mkdir -p "$TMP/x"
tar -xzf "$TMP/release.tar.gz" -C "$TMP/x"
SRC="$(dirname "$(find "$TMP/x" -path '*/usx/__main__.py' | head -n1)")"
[ -n "$SRC" ] && [ -f "$SRC/__init__.py" ] || die "the release archive does not contain the app"
SRC="$(dirname "$SRC")"

mkdir -p "$ROOT/versions"
rm -rf "$ROOT/versions/$TAG"
mv "$SRC" "$ROOT/versions/$TAG"
touch "$ROOT/versions/$TAG/.usx-managed"
ln -sfn "versions/$TAG" "$ROOT/current"

# ---- the `usx` command
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/usx" <<EOF
#!/usr/bin/env bash
# UniFi Support Explorer launcher (written by install.sh)
PY="$PY"
[ -x "\$PY" ] || PY="\$(command -v python3)"
export USX_INSTALL_ROOT="$ROOT"
export USX_LAUNCHER="$BIN_DIR/usx"
# put the installed app first on the import path (python -m would let a ./usx folder in the cwd win)
exec "\$PY" -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from usx.__main__ import main; sys.exit(main())' "$ROOT/current" "\$@"
EOF
chmod +x "$BIN_DIR/usx"

bold "Installed $TAG."
echo
echo "  usx ~/Downloads/support-XXXX-1234567890123.tgz    index a support file and open it in the browser"
echo "  usx                                               open the app on bundles already indexed"
echo "  usx update                                        install the newest release (also from the app's Updates page)"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo; echo "Add $BIN_DIR to your PATH, e.g.:  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zshrc && exec \$SHELL" ;;
esac
