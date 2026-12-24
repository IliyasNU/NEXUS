#!/usr/bin/env bash
# Устанавливает NEXUS в Ubuntu 24.04, в том числе внутри WSL2. Повторный запуск обновляет его.
#
#   curl -fsSL https://github.com/IliyasNU/NEXUS/releases/latest/download/setup.sh | bash
#       последний выпуск: команда nexus и готовый интерфейс
#   scripts/setup.sh
#       из клона репозитория: команда nexus работает прямо с этими файлами, интерфейс собирает Node.js
#   … --yes
#       ответить «да» на все вопросы
#
# То, что уже есть, скрипт не трогает. Перед каждым sudo и перед загрузкой uv он спрашивает.
#
# For developers: the texts are Russian because the user of NEXUS reads them (AGENTS.md).
set -euo pipefail

REPOSITORY=https://github.com/IliyasNU/NEXUS
UV_INSTALLER=https://github.com/astral-sh/uv/releases/download/0.14.0/uv-installer.sh
UV_CHECKSUM=1cf969be5fcc047c827961e3d01261692caa370a456a3c422cdb1e8baed247f3 # the script knows those of the program
APPARMOR_PROFILE=/etc/apparmor.d/nexus-bwrap

ok() { printf '✓ %s\n' "$*"; }
warn() { printf '! %s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; exit 1; }

ask() {
  [ -n "$yes" ] && return 0
  local answer=
  # The script itself may come through standard input. Without a terminal the answer is no.
  { read -r -p "  $1 [y/N] " answer </dev/tty; } 2>/dev/null || echo
  [[ $answer == [yYдД]* ]]
}

as_root() {
  if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

at_least() { [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n 1)" = "$1" ]; }

check_machine() {
  [ "$(uname -s)" = Linux ] || fail "NEXUS работает в Linux. В Windows запустите этот скрипт внутри WSL2."
  local kernel distribution
  kernel=$(uname -r)
  case "$kernel" in
    *[Mm]icrosoft*)
      [[ $kernel == *WSL2* || $kernel == *microsoft-standard* ]] ||
        fail "Это WSL 1. Выполните в PowerShell: wsl --set-version <дистрибутив> 2"
      ok "WSL2"
      ;;
  esac
  # shellcheck source=/dev/null
  distribution=$(. /etc/os-release && echo "${ID:-unknown} ${VERSION_ID:-}")
  if [ "$distribution" = "ubuntu 24.04" ]; then ok "Ubuntu 24.04"; else warn "Проверено на Ubuntu 24.04, а здесь $distribution"; fi
  case "${clone:-$HOME}" in
    /mnt/[a-z]/*) warn "Каталог на диске Windows: это медленно. Лучше склонируйте NEXUS в домашний каталог Linux." ;;
  esac
}

install_packages() {
  local missing=() version
  command -v git >/dev/null || missing+=(git)
  command -v curl >/dev/null || missing+=(curl ca-certificates)
  command -v bwrap >/dev/null || missing+=(bubblewrap)
  if [ ${#missing[@]} -gt 0 ]; then
    warn "Не хватает пакетов: ${missing[*]}"
    command -v apt-get >/dev/null || fail "Установите их средствами вашей системы и запустите скрипт снова."
    if ask "Выполнить: sudo apt-get install ${missing[*]} ?"; then
      as_root apt-get update -q
      as_root apt-get install -y -q "${missing[@]}"
    fi
  fi
  command -v git >/dev/null || fail "Без git NEXUS не работает."
  version=$(git version | awk '{print $3}')
  at_least 2.38 "$version" || fail "git $version слишком старый, нужен 2.38 или новее."
  ok "git $version"
}

# The same test as in src/nexus/isolation.py.
sandbox=(bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid)
sandbox_works() { "${sandbox[@]}" true 2>/dev/null; }
# Codex puts every command into a sandbox of its own, also when it already runs inside ours.
nesting_works() { "${sandbox[@]}" bwrap --ro-bind / / --dev /dev --unshare-user --unshare-pid --unshare-net true 2>/dev/null; }

prepare_sandbox() {
  # Ubuntu 24.04 forbids unprivileged user namespaces, which bubblewrap needs, unless an AppArmor profile
  # allows them. The one in Ubuntu's package apparmor-profiles is not enough: it blocks the nested sandbox,
  # and Codex then changes nothing. WSL2 normally has no such restriction.
  if command -v bwrap >/dev/null && ! sandbox_works &&
    [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ] && [ ! -e "$APPARMOR_PROFILE" ]; then
    warn "bubblewrap установлен, но его блокирует AppArmor."
    echo "  Это исправит профиль $APPARMOR_PROFILE. Цена: любая программа на этом компьютере сможет"
    echo "  создавать через bubblewrap пространства имён, а Ubuntu 24.04 запрещает их, чтобы труднее было"
    echo "  использовать ошибки ядра. Без профиля агенты работают без изоляции. Чтобы вернуть всё назад,"
    echo "  удалите файл и перезагрузите компьютер."
    if ask "Добавить профиль через sudo?"; then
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
    warn "Изоляции нет: NEXUS работает, но агенты могут прочитать и изменить всё, что доступно вам."
  elif ! sandbox_works; then
    warn "bubblewrap здесь не работает: NEXUS запустится, но агенты не будут изолированы. Подробности: nexus doctor"
  elif ! nesting_works; then
    warn "bubblewrap работает, но не внутри самого себя, поэтому Codex не сможет выполнять в нём команды. Если вы"
    warn "пользуетесь Codex, запишите isolation = \"none\" в ~/.nexus/nexus.toml. Изоляции тогда не будет."
  else
    ok "Изоляция агентов (bubblewrap)"
  fi
}

install_uv() {
  PATH="$HOME/.local/bin:$PATH" # where uv and nexus go; an older shell may not know it yet
  if ! command -v uv >/dev/null; then
    warn "Не хватает uv: он ставит Python и зависимости"
    ask "Скачать uv с его страницы на GitHub в ~/.local/bin? sudo не нужен." || fail "Без uv установить NEXUS нельзя."
    command -v curl >/dev/null || fail "Чтобы скачать uv, нужен curl."
    installer=$(mktemp)
    curl --proto '=https' -sSfL "$UV_INSTALLER" -o "$installer"
    echo "$UV_CHECKSUM  $installer" | sha256sum --check --status || fail "Загружен не тот файл, что ожидался. Попробуйте ещё раз."
    sh "$installer"
  fi
  ok "$(uv --version)"
}

install_clone() {
  (cd "$clone" && uv sync)
  local node
  node=$(node --version 2>/dev/null || echo "нет") # Ubuntu's own package is too old
  if command -v npm >/dev/null && at_least v22 "$node"; then
    (cd "$clone/web" && npm ci && npm run build)
    ok "Интерфейс собран"
  else
    warn "Интерфейс не собран: для этого нужен Node.js 22 или новее, а здесь: $node. Команды работают и без него."
    warn "Установите текущую LTS-версию (https://nodejs.org) и запустите скрипт снова. В готовом выпуске Node.js не нужен."
  fi
  constraints=$(mktemp)
  (cd "$clone" && uv export --quiet --frozen --no-dev --no-emit-project --no-hashes -o "$constraints" >/dev/null)
  uv tool install --quiet --force --constraints "$constraints" --editable "$clone"
}

install_release() {
  local files=${NEXUS_RELEASE_FILES:-} version # a directory or an address, for tests of a release that is not out yet
  if [ -z "$files" ]; then
    version=$(curl -fsSL -o /dev/null -w '%{url_effective}' "$REPOSITORY/releases/latest") || fail "GitHub недоступен."
    files="$REPOSITORY/releases/download/${version##*/}"
  fi
  constraints=$(mktemp)
  fetch "$files/constraints.txt" "$constraints" || fail "Готовых выпусков пока нет. Склонируйте репозиторий и запустите scripts/setup.sh."
  # The first line names the package. The rest are the versions of the libraries this release was tested with.
  uv tool install --quiet --force --constraints "$constraints" "$files/$(head -n 1 "$constraints" | cut -c3-)"
}

fetch() {
  case "$1" in
    https://*) curl --proto '=https' -fsSL "$1" -o "$2" ;;
    *) cp "$1" "$2" ;;
  esac
}

main() {
  yes='' clone='' installed='' installer='' constraints=''
  trap 'rm -f "$installer" "$constraints"' EXIT
  case "${1:-}" in
    "") ;;
    -y | --yes) yes=1 ;;
    *) fail "Есть только параметр --yes: ответить «да» на все вопросы." ;;
  esac
  local here=${BASH_SOURCE[0]:-} known=
  if [ -n "$here" ] && [ -f "$(dirname "$here")/../src/nexus/cli.py" ]; then
    clone=$(cd "$(dirname "$here")/.." && pwd)
  fi

  check_machine
  install_packages
  prepare_sandbox
  command -v nexus >/dev/null && known=1
  install_uv
  if [ -n "$clone" ]; then install_clone; else install_release; fi
  installed=$(nexus --version)
  ok "NEXUS $installed"

  echo
  if [ -z "$known" ]; then
    uv tool update-shell --quiet || true
    echo "Команда nexus появится в новом терминале. Дальше:"
  else
    echo "Если NEXUS запущен, перейдите на эту версию: nexus restart. Дальше:"
  fi
  echo "  nexus demo      показать главное на имитации агентов: 10 секунд, бесплатно"
  echo "  nexus doctor    что готово на этом компьютере"
  echo "  nexus open      запустить NEXUS и открыть интерфейс"
}

main "$@" # the last line, so that a download that broke off runs nothing
