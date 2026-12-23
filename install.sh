#!/usr/bin/env sh
# Cimcime installer for macOS and Linux. Windows: use install.ps1.
# Usage: curl -fsSL https://raw.githubusercontent.com/barisdemirkap/cimcime/master/install.sh | sh
set -eu

REPO_URL="${CIMCIME_REPO_URL:-https://github.com/barisdemirkap/cimcime}"

say() { printf '%s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1; }

# Run git, do not only look for it: a Mac without Apple's command line tools has a /usr/bin/git that cannot run.
if ! git --version >/dev/null 2>&1; then
  say "git is required and does not run on this computer yet."
  say "macOS: run 'xcode-select --install', wait until it has finished, then run this installer again."
  say "Linux: install git with your package manager (https://git-scm.com)."
  exit 1
fi

if ! need uv; then
  say "Installing uv (Python package manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
fi

say "Installing cimcime..."
uv tool install --force "git+${REPO_URL}"

say ""
say "Installed. Next steps, in a NEW terminal window:"
say "  gh auth login                            # sign in to GitHub"
say "  gh repo create cimcime-state --private   # your own repository for Cimcime's to-do list"
say "  cimcime init YOU/cimcime-state           # YOU = your GitHub user name"
say "  cimcime doctor                           # check the install"
say ""
say "If 'cimcime' is not found, add \$HOME/.local/bin to your PATH (uv tool update-shell)."
