#!/bin/sh
# Installs DocKitchen on macOS or Linux:
#   curl -LsSf https://github.com/DataKitchen/dockitchen/releases/latest/download/install.sh | sh
# Safe to run again: it upgrades in place. It makes sure Git is there first (Apple's developer tools on a Mac, the
# system's git on Linux), then installs uv if it is missing, then DocKitchen with uv.
# The whole script is one function, read in full before anything runs, so nothing it starts can read the rest of it
# from the pipe.

set -eu

DOCKITCHEN_VERSION="0.5.4"

dk_git_floor_ok() {
    # $1 is `git --version` output ("git version 2.39.5 (Apple Git-154)"): is it 2.30 or newer?
    v=${1#git version }
    major=${v%%.*}
    rest=${v#*.}
    minor=${rest%%[!0-9]*}
    case "$major$minor" in '' | *[!0-9]*) return 1 ;; esac
    [ "$major" -gt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -ge 30 ]; }
}

dk_git_hint() {
    echo "  Debian/Ubuntu: sudo apt install git"
    echo "  Fedora: sudo dnf install git"
    echo "  Arch: sudo pacman -S git"
}

dk_mac_git() {
    # Never run git before `xcode-select -p` works: on a Mac without the tools, /usr/bin/git raises the same dialog.
    if xcode-select -p >/dev/null 2>&1; then
        return 0
    fi
    echo "Installing Apple's developer tools, which include Git. A window will ask you to confirm. This takes about 5 to 15 minutes."
    xcode-select --install >/dev/null 2>&1 || true
    echo "Waiting for the developer tools. If you closed that window, press Ctrl-C and run this line again."
    tries=0
    while [ "$tries" -lt 270 ]; do        # every 10 seconds for up to 45 minutes
        sleep "${DOCKITCHEN_POLL_SECONDS:-10}"
        if xcode-select -p >/dev/null 2>&1; then
            echo "Apple's developer tools are installed."
            return 0
        fi
        tries=$((tries + 1))
    done
    echo "The developer tools are not installed yet. When they are, run this line again."
    exit 1
}

dk_linux_git() {
    if ! command -v git >/dev/null 2>&1; then
        echo "DocKitchen needs Git. Install it, then run this line again:"
        dk_git_hint
        exit 1
    fi
    found=$(git --version 2>/dev/null || true)
    if ! dk_git_floor_ok "$found"; then
        echo "DocKitchen needs Git 2.30 or newer, and this computer has ${found:-an unknown version}."
        echo "Update it, then run this line again:"
        dk_git_hint
        exit 1
    fi
}

dk_install_uv() {
    echo "Installing uv, which installs DocKitchen and the Python it runs on."
    if command -v curl >/dev/null 2>&1; then
        curl --proto '=https' --tlsv1.2 -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget --https-only -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "Installing uv needs curl or wget. Install one of them, then run this line again."
        exit 1
    fi
    # uv's installer puts uv here; it is on PATH in a new terminal, so put it on this run's PATH now.
    for dir in "$HOME/.cargo/bin" "$HOME/.local/bin" "${XDG_BIN_HOME:-}" "${UV_INSTALL_DIR:-}"; do
        if [ -n "$dir" ]; then PATH="$dir:$PATH"; fi
    done
    export PATH
    if ! command -v uv >/dev/null 2>&1; then
        echo "uv was installed, but this terminal cannot find it. Open a new terminal, then run this line again."
        exit 1
    fi
}

dk_on_start_path() {
    # Is $1 on the PATH this script started with? That is the PATH your terminal has; folders added for this run
    # (uv's, when it was just installed) are not on it until you open a new terminal.
    (PATH="$DK_START_PATH"; command -v "$1" >/dev/null 2>&1)
}

dk_main() {
    DK_START_PATH="$PATH"
    case "$(uname -s)" in
        Darwin) dk_mac_git ;;
        MINGW* | MSYS* | CYGWIN*)
            echo "On Windows, use the PowerShell line instead:"
            echo '  powershell -ExecutionPolicy ByPass -c "irm https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"'
            exit 1
            ;;
        *) dk_linux_git ;;
    esac
    command -v uv >/dev/null 2>&1 || dk_install_uv
    echo "Installing DocKitchen $DOCKITCHEN_VERSION."
    uv tool install --upgrade --python 3.12 "dockitchen[anthropic,litellm]==$DOCKITCHEN_VERSION" </dev/null
    if dk_on_start_path dockitchen; then
        echo "Now run: dockitchen start"
    else
        uv tool update-shell </dev/null || true
        echo "Open a new terminal, then run: dockitchen start"
    fi
}

dk_main "$@"
