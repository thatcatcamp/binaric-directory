#!/usr/bin/env sh
# Install the `binaric` CLI (idempotent). Used by CI and local developers.
#
# Resolution order:
#   1. If `binaric` is already on PATH, do nothing.
#   2. If BINARIC_INSTALL_URL is set, fetch and run that install script.
#   3. If BINARIC_INSTALL_PIP is set, `pip install` that specifier.
#   4. Otherwise, download the prebuilt GitHub release binary for this host.
#      By default it resolves the NEWEST release by publish time (including
#      pre-releases; the GitHub API's default created_at order can put a newer
#      release behind an older one).
#      - BINARIC_REPO    (default: lpreimesberger/Binaric)
#      - BINARIC_RELEASE (optional: pin to a specific tag, e.g. 0.1+4)
#
# GitHub API calls use GITHUB_TOKEN when present (GitHub Actions) to avoid the
# shared-IP rate limit on unauthenticated requests.
set -eu

if command -v binaric >/dev/null 2>&1; then
  echo "binaric already installed: $(binaric version 2>&1 | head -n 1 || true)"
  exit 0
fi

detect_target() {
  arch="$(uname -m)"
  case "$arch" in
    x86_64|amd64) arch="x86_64" ;;
    aarch64|arm64) arch="aarch64" ;;
    *) echo "unsupported architecture: $arch" >&2; exit 1 ;;
  esac
  case "$(uname -s)" in
    Linux)  echo "${arch}-unknown-linux-gnu" ;;
    Darwin) echo "${arch}-apple-darwin" ;;
    *) echo "unsupported OS: $(uname -s)" >&2; exit 1 ;;
  esac
}

api_releases() {
  # Print recent release JSON (including pre-releases) for $1. Callers must
  # sort by published_at: GitHub's default order is created_at, which can rank
  # a newly published release behind an older one.
  repo="$1"
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    curl -fsSL -H "Authorization: Bearer ${GITHUB_TOKEN}" \
      "https://api.github.com/repos/${repo}/releases?per_page=100"
  else
    curl -fsSL "https://api.github.com/repos/${repo}/releases?per_page=100"
  fi
}

install_from_release() {
  repo="${BINARIC_REPO:-lpreimesberger/Binaric}"
  release="${BINARIC_RELEASE:-}"
  target="$(detect_target)"
  asset="binaric-${target}.tar.gz"

  if [ -n "$release" ]; then
    url="https://github.com/${repo}/releases/download/${release}/${asset}"
  else
    echo "resolving newest release (incl. pre-releases) of ${repo}"
    url="$(api_releases "$repo" | python3 -c '
import json, sys
want = sys.argv[1]
rels = [r for r in json.load(sys.stdin) if not r.get("draft")]
rels.sort(key=lambda r: (r.get("published_at") or r.get("created_at") or "", r.get("tag_name") or ""), reverse=True)
for rel in rels:
    for a in rel.get("assets", []):
        if a.get("name") == want:
            print(a["browser_download_url"])
            raise SystemExit(0)
raise SystemExit(1)
' "$asset")"
    [ -n "$url" ] || { echo "asset ${asset} not found in the newest release of ${repo}" >&2; exit 1; }
  fi

  echo "downloading ${asset}"
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL "$url" -o "$tmp/binaric.tar.gz"
  tar -xzf "$tmp/binaric.tar.gz" -C "$tmp"
  dir="${HOME}/.local/bin"
  mkdir -p "$dir"
  cp "$tmp/binaric" "$dir/binaric"
  chmod +x "$dir/binaric"
  if [ -n "${GITHUB_PATH:-}" ]; then
    echo "$dir" >> "$GITHUB_PATH"   # GitHub Actions: make it available to later steps
  else
    echo "installed to $dir/binaric (ensure $dir is on your PATH)"
    PATH="$dir:$PATH"
    export PATH
  fi
}

if [ -n "${BINARIC_INSTALL_URL:-}" ]; then
  echo "installing binaric from BINARIC_INSTALL_URL"
  curl -fsSL "$BINARIC_INSTALL_URL" | sh
elif [ -n "${BINARIC_INSTALL_PIP:-}" ]; then
  echo "installing binaric via pip: $BINARIC_INSTALL_PIP"
  python3 -m pip install "$BINARIC_INSTALL_PIP"
else
  install_from_release
fi

command -v binaric >/dev/null 2>&1 || { echo "binaric install did not put binaric on PATH" >&2; exit 1; }
echo "binaric: $(binaric version 2>&1 | head -n 1 || true)"
