#!/bin/sh
# zenos installer - macOS, Linux and Windows through WSL (a native Windows installer comes later). Creates zenos's own virtual environment under $ZENOS_HOME
# (default ~/.zenos); never touches system or project Python packages.
#
# Usage: curl -fsSL https://github.com/zenos-ai/zenos/releases/latest/download/install.sh | sh
#
# ZENOS_SOURCE is what gets installed into that environment. Default "release": the newest release
# on GitHub Releases (ZENOS_RELEASES_REPO, default zenos-ai/zenos), its wheel checked against the
# release's SHA256SUMS. While that repository is private this needs a GitHub login: GITHUB_TOKEN or
# GH_TOKEN, or `gh auth login` (the token only goes to api.github.com and is not saved). Other
# values: "git+<url>@<ref>", or a local checkout path. After installing, `zenos update` and the
# daily automatic check keep it up to date.
#
# To install or upgrade to one exact commit of a checkout (uncommitted changes are never picked
# up), run this from it - a running local server is restarted on the new code, the graph is kept:
#   ZENOS_SOURCE="git+file://$PWD@$(git rev-parse HEAD)" ./install.sh
set -eu

ZENOS_HOME="${ZENOS_HOME:-$HOME/.zenos}"
ZENOS_SOURCE="${ZENOS_SOURCE:-release}"
VENV_DIR="$ZENOS_HOME/venv"
BIN_DIR="$ZENOS_HOME/bin"

say() { printf '%s\n' "$*" >&2; }
fail() { say "zenos install failed: $*"; exit 1; }

case "$(uname -s)" in
    Darwin|Linux) ;;
    MINGW*|MSYS*|CYGWIN*) fail "on Windows, install zenos inside WSL (Windows Subsystem for Linux): open a WSL terminal (wsl --install once, from PowerShell) and run this installer there" ;;
    *) fail "unsupported OS $(uname -s) - zenos installs on macOS, Linux and Windows through WSL" ;;
esac

PYTHON=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        version="$("$candidate" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo 0.0)"
        major="${version%%.*}"
        minor="${version#*.}"
        if [ "$major" -eq 3 ] && [ "$minor" -ge 10 ]; then
            PYTHON="$candidate"
            break
        fi
    fi
done
[ -n "$PYTHON" ] || fail "no Python 3.10+ found - install one (python.org, or your OS package manager) and re-run"
say "Using $PYTHON ($("$PYTHON" --version 2>&1))"

mkdir -p "$ZENOS_HOME" "$BIN_DIR"

if [ ! -x "$VENV_DIR/bin/python" ]; then
    say "Creating zenos's own environment at $VENV_DIR"
    "$PYTHON" -m venv "$VENV_DIR"
fi

[ -x "$VENV_DIR/bin/pip" ] || fail "$VENV_DIR was created without pip - delete it and re-run"

if [ "$ZENOS_SOURCE" = release ]; then
    TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
    if [ -z "$TOKEN" ] && command -v gh >/dev/null 2>&1; then TOKEN="$(gh auth token 2>/dev/null || true)"; fi
    mkdir -p "$ZENOS_HOME/downloads"
    WHEEL="$(ZENOS_GH_TOKEN="$TOKEN" "$VENV_DIR/bin/python" -I - "$ZENOS_HOME/downloads" <<'PY'
import hashlib, json, os, re, sys, urllib.request
api = os.environ.get("ZENOS_RELEASES_API", "https://api.github.com").rstrip("/")
repo = os.environ.get("ZENOS_RELEASES_REPO", "zenos-ai/zenos")
token = os.environ.get("ZENOS_GH_TOKEN")
def get(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "zenos-installer"})
    if token and url.startswith(api + "/"):
        req.add_header("Authorization", "Bearer " + token)
    return urllib.request.urlopen(req, timeout=300).read()
try:
    rel = json.loads(get(f"{api}/repos/{repo}/releases/latest"))
except Exception as exc:
    sys.exit(f"cannot read the latest release of github.com/{repo} ({exc})"
             + ("" if token else " - a private repository needs GITHUB_TOKEN or `gh auth login`"))
assets = {a["name"]: a for a in rel.get("assets") or []}
wheel = next((n for n in assets if re.fullmatch(r"zenos-[^-]+-py3-none-any\.whl", n)), None)
if not wheel or "SHA256SUMS" not in assets:
    sys.exit(f"release {rel.get('tag_name')} has no wheel or no SHA256SUMS")
sums = get(assets["SHA256SUMS"]["url"], "application/octet-stream").decode()
want = next((l.split()[0] for l in sums.splitlines() if l.strip().endswith(wheel)), "")
blob = get(assets[wheel]["url"], "application/octet-stream")
if hashlib.sha256(blob).hexdigest() != want.lower():
    sys.exit(f"{wheel} does not match the release's SHA256SUMS")
path = os.path.join(sys.argv[1], wheel)
open(path, "wb").write(blob)
print(path)
PY
)" || fail "could not download the release"
    ZENOS_SOURCE="$WHEEL"
fi

say "Installing zenos from $ZENOS_SOURCE (this may take a minute)"
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
# [connect] (flask) is the HTTP server zenos init starts and connects to - not optional for a
# real install. [embed]/[cluster]/[cards]/[dev] stay opt-in (card generation, R&D clustering,
# running this repo's own test suite): zenos.recommend.scope embeds locally via onnxruntime,
# in the base dependencies, not those extras.
case "$ZENOS_SOURCE" in
    git+*) SPEC="zenos[connect] @ $ZENOS_SOURCE" ;;  # extras go on the name, not after the ref
    *.whl) SPEC="zenos[connect] @ file://$ZENOS_SOURCE" ;;
    *) SPEC="${ZENOS_SOURCE}[connect]" ;;
esac
"$VENV_DIR/bin/pip" install --quiet "$SPEC"
# The version number does not change between commits, so pip would call the old copy up to date.
"$VENV_DIR/bin/pip" install --quiet --force-reinstall --no-deps "$SPEC"

ln -sf "$VENV_DIR/bin/zenos" "$BIN_DIR/zenos"

if [ -f "$ZENOS_HOME/server.pid" ]; then
    "$VENV_DIR/bin/python" -I -c 'import sys; from zenos.connect import bootstrap; bootstrap.restart(sys.argv[1])' \
        "$ZENOS_HOME" || fail "installed, but the server did not restart - see $ZENOS_HOME/server.log"
fi

say ""
say "zenos installed at $ZENOS_HOME."
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) say "Add it to your PATH: export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac
say "Next: cd into a repo and run 'zenos init' - the first run on this machine also starts your local zenos server."
