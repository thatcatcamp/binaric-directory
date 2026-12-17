#!/usr/bin/env sh
# Install the `binaric` CLI (idempotent). Used by CI and local developers.
#
# Resolution order:
#   1. If `binaric` is already on PATH, do nothing.
#   2. If BINARIC_INSTALL_URL is set, fetch and run that install script.
#   3. If BINARIC_INSTALL_PIP is set, `pip install` that specifier.
#   4. Otherwise print instructions and exit 1.
set -eu

if command -v binaric >/dev/null 2>&1; then
  echo "binaric already installed: $(binaric --version 2>&1 | head -n 1)"
  exit 0
fi

if [ -n "${BINARIC_INSTALL_URL:-}" ]; then
  echo "installing binaric from BINARIC_INSTALL_URL"
  curl -fsSL "$BINARIC_INSTALL_URL" | sh
elif [ -n "${BINARIC_INSTALL_PIP:-}" ]; then
  echo "installing binaric via pip: $BINARIC_INSTALL_PIP"
  python3 -m pip install "$BINARIC_INSTALL_PIP"
else
  echo "binaric CLI not found." >&2
  echo "Set BINARIC_INSTALL_URL (install-script URL) or BINARIC_INSTALL_PIP" >&2
  echo "(pip specifier), or install binaric yourself and put it on PATH." >&2
  exit 1
fi

command -v binaric >/dev/null 2>&1 || { echo "binaric install did not put binaric on PATH" >&2; exit 1; }
binaric --version 2>&1 | head -n 1
