#!/usr/bin/env bash
# Prepares a fresh clone of NEXUS on Ubuntu 24.04, also inside WSL2.
# Safe to run again: what is already there is left alone. Asks before every use of sudo and before
# every download that is not a package of the project.
#
#   scripts/setup.sh          ask before each change to the system
#   scripts/setup.sh --yes    answer every question with yes
set -euo pipefail

UV_INSTALLER=https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh
APPARMOR_PROFILE=/etc/apparmor.d/nexus-bwrap

yes=
case "${1:-}" in
  "") ;;
  -y | --yes) yes=1 ;;
  *) sed -n '2,7s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

ok() { printf '✓ %s\n' "$*"; }
warn() { printf '! %s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; exit 1; }

ask() {
  [ -n "$yes" ] && return 0
  local answer=
  read -r -p "  $1 [y/N] " answer || echo # end of input counts as no
  [[ $answer == [yY]* ]]
}

as_root() {
  if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# -- the machine ---------------------------------------------------------------------------------

[ "$(uname -s)" = Linux ] || fail "NEXUS needs Linux. On Windows, run this inside WSL2."
kernel=$(uname -r)
case "$kernel" in
  *[Mm]icrosoft*)
    [[ $kernel == *WSL2* || $kernel == *microsoft-standard* ]] || fail "This is WSL 1. In PowerShell: wsl --set-version <distribution> 2"
    ok "WSL2"
    ;;
esac
# shellcheck source=/dev/null
distribution=$(. /etc/os-release && echo "${ID:-unknown} ${VERSION_ID:-}")
if [ "$distribution" = "ubuntu 24.04" ]; then ok "Ubuntu 24.04"; else warn "Made for Ubuntu 24.04, this is $distribution"; fi
case "$PWD" in
  /mnt/[a-z]/*) warn "This clone is on a Windows disk, which is slow. Better: clone it into your Linux home directory." ;;
esac

# -- system packages -----------------------------------------------------------------------------

missing=()
command -v git >/dev/null || missing+=(git)
command -v curl >/dev/null || missing+=(curl ca-certificates)
command -v bwrap >/dev/null || missing+=(bubblewrap)
if [ ${#missing[@]} -gt 0 ]; then
  warn "Missing packages: ${missing[*]}"
  command -v apt-get >/dev/null || fail "Install them with the package manager of your system, then run this again."
  if ask "Run: sudo apt-get install ${missing[*]} ?"; then
    as_root apt-get update -q
    as_root apt-get install -y -q "${missing[@]}"
  fi
fi
command -v git >/dev/null || fail "NEXUS does not work without git."
version=$(git version | awk '{print $3}')
[ "$(printf '2.38\n%s\n' "$version" | sort -V | head -n 1)" = 2.38 ] || fail "git $version is too old, 2.38 is needed."
ok "git $version"

# The same test as in src/nexus/isolation.py.
sandbox=(bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid)
sandbox_works() { "${sandbox[@]}" true 2>/dev/null; }
# Codex puts every command into a sandbox of its own, also when it already runs inside ours.
nesting_works() { "${sandbox[@]}" bwrap --ro-bind / / --dev /dev --unshare-user --unshare-pid --unshare-net true 2>/dev/null; }

# Ubuntu 24.04 forbids unprivileged user namespaces, which bubblewrap needs, unless an AppArmor profile
# allows them. The one in Ubuntu's package apparmor-profiles is not enough: it blocks the nested sandbox,
# and Codex then changes nothing. WSL2 normally has no such restriction.
if command -v bwrap >/dev/null && ! sandbox_works &&
  [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ] && [ ! -e "$APPARMOR_PROFILE" ]; then
  warn "bubblewrap is installed, but AppArmor blocks it."
  echo "  A profile in $APPARMOR_PROFILE can allow it. The price: every program on this machine can then"
  echo "  use bubblewrap to create user namespaces, which Ubuntu 24.04 restricts to make kernel bugs harder"
  echo "  to exploit. Without the profile, agents run without isolation. To undo it later, delete the file"
  echo "  and restart."
  if ask "Use sudo to add this profile?"; then
    as_root tee "$APPARMOR_PROFILE" >/dev/null <<'PROFILE'
# Added by scripts/setup.sh of NEXUS: lets bubblewrap create user namespaces.
abi <abi/4.0>,
include <tunables/global>

profile nexus-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
PROFILE
    as_root apparmor_parser -r "$APPARMOR_PROFILE"
  fi
fi

if ! command -v bwrap >/dev/null; then
  warn "No sandbox: NEXUS works, but agents run without isolation (docs/adr/0005-separation-of-duties.md)."
elif ! sandbox_works; then
  warn "bubblewrap does not work here: NEXUS runs, but agents are not isolated. Details: uv run nexus doctor"
elif ! nesting_works; then
  warn "bubblewrap works, but not inside itself, so Codex cannot run commands in it. If you use Codex, put"
  warn "isolation = \"none\" into ~/.nexus/nexus.toml. Agents can then read the NEXUS home."
else
  ok "bubblewrap works"
fi

# -- NEXUS ---------------------------------------------------------------------------------------

new_uv=
if ! command -v uv >/dev/null && [ -x "$HOME/.local/bin/uv" ]; then
  PATH="$HOME/.local/bin:$PATH" # installed earlier, but this shell does not know it yet
  new_uv=1
fi
if ! command -v uv >/dev/null; then
  warn "Missing: uv, which installs Python and the dependencies"
  ask "Download uv from its GitHub releases into ~/.local/bin? No sudo." || fail "NEXUS cannot be installed without uv."
  command -v curl >/dev/null || fail "curl is needed to download uv."
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  curl --proto '=https' -sSfL "$UV_INSTALLER" -o "$installer"
  sh "$installer"
  PATH="$HOME/.local/bin:$PATH"
  new_uv=1
fi
ok "$(uv --version)"
uv sync
ok "NEXUS $(uv run --no-sync nexus version)"

# -- dashboard -----------------------------------------------------------------------------------

node_version=$(node --version 2>/dev/null || echo none) # Ubuntu's own package is too old
if ! command -v npm >/dev/null || [ "$(printf 'v22\n%s\n' "$node_version" | sort -V | head -n 1)" != v22 ]; then
  warn "The dashboard was not built: it needs Node.js 22 or newer, this machine has: $node_version."
  warn "Install a current LTS version (https://nodejs.org), then run this again. The command line works without it."
else
  (cd web && npm ci && npm run build)
  ok "Dashboard built"
fi

echo
[ -z "$new_uv" ] || echo "uv is new here: open a new terminal first, or run  export PATH=\"\$HOME/.local/bin:\$PATH\""
echo "Next:  uv run nexus demo      (simulated agents, about 10 seconds, costs nothing)"
echo "       uv run nexus doctor    (what is ready on this machine)"
