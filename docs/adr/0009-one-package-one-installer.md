# 0009. One package with everything in it, one installer, and a way to outlive a WSL window

Status: accepted

## Context

NEXUS used to be a clone in which the user typed `uv run nexus serve` and kept the terminal open. The
dashboard had to be built with Node.js, and the libraries were whatever was newest on that day.

## Decision

- **One wheel** contains the dashboard. Only who builds it needs Node.js. `hatch_build.py` refuses a release
  without the dashboard.
- **One script**, `scripts/setup.sh`, prepares the machine and installs: the latest release if it comes through
  a pipe, otherwise the clone it lies in. Running it again updates. It uses `uv tool`, so NEXUS has an
  environment of its own and puts one command, `nexus`, on the path.
- **Fixed versions.** `constraints.txt` is part of a release and lists the libraries it was tested with.
- **CI publishes what it has tried.** The files that were installed and used in the job `package` become the
  release when a version is tagged. Nobody builds a release by hand.
- **Background.** `nexus start` writes a script with the environment of the terminal, because neither systemd
  nor Windows knows the PATH where the agent CLIs are, and starts it. `nexus stop` finds the process through
  the lock that the daemon holds. Agents survive both ([ADR 0003](0003-detached-run-supervisor.md)).
- **WSL.** Windows ends a distribution soon after the last program that was started from Windows has gone, and
  [services do not count](https://learn.microsoft.com/windows/wsl/systemd). So `nexus start` asks PowerShell for
  a hidden `wsl.exe` that runs the script. If that does not work, NEXUS runs as an ordinary background process
  and says that it needs an open window. `nexus autostart` creates a shortcut in the startup folder there, and a
  user service of systemd everywhere else.

## Evidence

CI runs the installer, the update, the background and systemd on every push, and on a real Windows with WSL2
[tests/wsl.ps1](../../tests/wsl.ps1): installed, started, left alone for longer than Windows waits, opened in
the browser of Windows, started with Windows, removed. It also shows that the hidden process is needed: without
it, Windows ends WSL although something still runs in it. Then the whole test suite runs inside of WSL. The
machines of GitHub have Windows Server 2025, build 26100 like Windows 11 24H2. Windows 11 itself has not been
tried.
