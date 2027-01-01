#!/bin/sh
# Publish a zenos release on GitHub Releases (RELEASE_PLAN.md, R2). Mo runs it; it never pushes code.
#
#   sh scripts/release.sh            check everything and show what would be published
#   sh scripts/release.sh --go       publish it
#
# The release is tagged v<version from pyproject.toml> and carries the wheel, the source package,
# SHA256SUMS (installed copies refuse a wheel without a matching checksum) and install.sh. Its notes
# are that version's section of CHANGELOG.md. Needs `gh` logged in with access to the repository.
set -eu
REPO="${ZENOS_RELEASES_REPO:-zenos-ai/zenos}"
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
TAG="v$VERSION"
[ -n "$VERSION" ] || { echo "no version in pyproject.toml"; exit 1; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "uncommitted changes: commit first"; exit 1; }
NOTES=$(awk -v v="$VERSION" '/^## /{p = (index($0, "## " v) == 1)} p' CHANGELOG.md)
[ -n "$NOTES" ] || { echo "CHANGELOG.md has no section for $VERSION"; exit 1; }
if gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  echo "$TAG is already released on $REPO: raise the version in pyproject.toml first"; exit 1
fi

DIST=$(mktemp -d)
trap 'rm -rf "$DIST"' EXIT
uv build -q --sdist --wheel -o "$DIST"
cp install.sh "$DIST/install.sh"
(cd "$DIST" && shasum -a 256 zenos-* install.sh > SHA256SUMS)
printf '%s\n' "$NOTES" > "$DIST/NOTES.md"

echo "Release $TAG on $REPO from commit $(git rev-parse --short HEAD):"
(cd "$DIST" && ls -l zenos-* install.sh SHA256SUMS | awk '{print "  " $NF " (" $5 " bytes)"}')
if [ "${1:-}" != "--go" ]; then
  echo "Nothing published. Run again with --go to publish."
  exit 0
fi
gh release create "$TAG" --repo "$REPO" --title "zenos $VERSION" --notes-file "$DIST/NOTES.md" \
  --target "$(git rev-parse HEAD)" "$DIST"/zenos-* "$DIST/install.sh" "$DIST/SHA256SUMS"
echo "Published $TAG. Installed copies pick it up at their next daily check, or with: zenos update"
