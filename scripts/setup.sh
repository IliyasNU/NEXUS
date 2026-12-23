#!/usr/bin/env bash
# Prepares a fresh clone of NEXUS on Ubuntu 24.04, also inside WSL2.
# Safe to run again: what is already there is left alone. Asks before every use of sudo and before
# every download that is not a package of the project.
#
#   scripts/setup.sh          ask before each change to the system
#   scripts/setup.sh --yes    answer every question with yes
set -euo pipefail

UV_INSTALLER=https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh
APPARMOR_PROFILE=bwrap-userns-restrict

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
sandbox_works() {
  bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid true 2>/dev/null
}

# Ubuntu 24.04 forbids unprivileged user namespaces, which bubblewrap needs, unless an AppArmor profile
# allows them. Ubuntu ships such a profile switched off. WSL2 normally has no such restriction.
if ! command -v bwrap >/dev/null; then
  warn "No sandbox: NEXUS works, but agents run without isolation (docs/adr/0005-separation-of-duties.md)."
elif sandbox_works; then
  ok "bubblewrap works"
else
  if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ] &&
    [ ! -e "/etc/apparmor.d/$APPARMOR_PROFILE" ]; then
    warn "bubblewrap is installed, but AppArmor blocks it."
    if ask "Use sudo to install apparmor-profiles and switch on Ubuntu's own profile for bubblewrap?"; then
      as_root apt-get install -y -q apparmor-profiles
      as_root install -m 644 "/usr/share/apparmor/extra-profiles/$APPARMOR_PROFILE" /etc/apparmor.d/
      as_root apparmor_parser -r "/etc/apparmor.d/$APPARMOR_PROFILE"
    fi
  fi
  if sandbox_works; then
    ok "bubblewrap works"
  else
    warn "bubblewrap does not work here: NEXUS runs, but agents are not isolated. Details: uv run nexus doctor"
  fi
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

if [ ! -e web/package.json ]; then
  ok "This version has no web/ directory, so there is no dashboard to build. The command line does everything."
elif ! command -v npm >/dev/null; then
  warn "No Node.js, so the dashboard was not built. Install a current LTS version (https://nodejs.org), then run this again."
else
  (cd web && npm ci && npm run build)
  ok "Dashboard built"
fi

echo
[ -z "$new_uv" ] || echo "uv is new here: open a new terminal first, or run  export PATH=\"\$HOME/.local/bin:\$PATH\""
echo "Next:  uv run nexus demo      (simulated agents, about 10 seconds, costs nothing)"
echo "       uv run nexus doctor    (what is ready on this machine)"
