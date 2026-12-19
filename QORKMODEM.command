#!/usr/bin/env bash
set -eu
HERE="$(cd "$(dirname "$0")" && pwd -P)"
BASE="$HOME/Library/Application Support/QORKMODEM"
ENGINE="$HOME/qorkmodem-engine"
BIN="$ENGINE/build/dmodemd/dmodemd"
PYTHON="${QORKMODEM_PYTHON:-python3}"
if [[ "$(uname -s)" != Darwin ]]; then
    echo 'This launcher is intended for macOS 11+.'
    exit 1
fi
if [[ "$EUID" == 0 ]]; then
    echo 'Run as your usual user, not sudo.'
    exit 1
fi
mkdir -p "$BASE"
chmod 700 "$BASE"
if [[ "${1:-}" == build || ! -x "$BIN" ]]; then
    if [[ "${1:-}" != build ]]; then
        echo 'First run: download and compile the AGPL-licensed D-Modem engine.'
        echo 'This will use network access, disk space and CPU. No sudo or network configuration.'
        printf 'Build now? [y/N] '
        read -r answer
        case "$answer" in y|Y|yes|YES) ;; *) exit 0 ;; esac
    fi
    if ! xcode-select -p >/dev/null 2>&1; then
        echo 'Install Apple Command Line Tools using xcode-select --install, then retry.'
        exit 1
    fi
    if ! command -v cmake >/dev/null 2>&1; then
        echo 'Install a Big Sur-compatible CMake, add it to PATH, then retry.'
        echo 'Official downloads: https://cmake.org/download/'
        exit 1
    fi
    if [[ ! -e "$ENGINE" ]]; then
        if [[ -d "$BASE/engine/.git" ]]; then
            git clone --local "$BASE/engine" "$ENGINE"
        else
            git clone https://github.com/D-Modem/D-Modem.git "$ENGINE"
        fi
    elif [[ ! -d "$ENGINE/.git" ]]; then
        echo "Existing engine directory isn't a git checkout: $ENGINE"
        exit 1
    fi
    # Do not update/reset/modify the user's source checkout on later launches.
    (
        cd "$ENGINE"
        git rev-parse HEAD
        cmake -B build -DCMAKE_OSX_DEPLOYMENT_TARGET=11.0
        cmake --build build --target dmodemd --parallel 2
    )
    [[ -x "$BIN" ]] || { echo 'Build did not produce the expected modem executable.'; exit 1; }
    if [[ "${1:-}" == build ]]; then
        echo "Engine built: $BIN"
        exit 0
    fi
fi
if ! command -v "$PYTHON" >/dev/null 2>&1 || ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3,8))'; then
    echo 'Python 3.8 or later required. No pip packages are needed.'
    exit 1
fi
# Build a small, process-local scheduling guard. No source checkout edits.
GUARD="$BASE/normal-sched-audio-0.9.dylib"
if [[ ! -f "$GUARD" || "$HERE/normal_sched.c" -nt "$GUARD" || "$HERE/audio_tap.c" -nt "$GUARD" || "$HERE/rtp_audio.h" -nt "$GUARD" ]]; then
    echo "Preparing QORKMODEM's normal-priority scheduling guard..."
    GUARD_TEMP="$(mktemp -d "$BASE/sched-build.XXXXXXXX")"
    if ! /usr/bin/clang -dynamiclib -O2 -mmacosx-version-min=11.0 "$HERE/normal_sched.c" "$HERE/audio_tap.c" -o "$GUARD_TEMP/guard.dylib"; then
        rm -rf "$GUARD_TEMP"
        echo "ROSSO: scheduling guard build failed. Refusing to run unguarded."
        exit 1
    fi
    mv -f "$GUARD_TEMP/guard.dylib" "$GUARD"
    rm -rf "$GUARD_TEMP"
fi
export QORKMODEM_SCHED_GUARD="$GUARD"
SPEAKER="$BASE/QorkSpeaker-0.9"
if [[ ! -x "$SPEAKER" || "$HERE/speaker.c" -nt "$SPEAKER" || "$HERE/rtp_audio.h" -nt "$SPEAKER" ]]; then
    echo "Building QORK's native Core Audio speaker..."
    TEMP="$(mktemp -d "$BASE/speaker-build.XXXXXXXX")"
    if /usr/bin/clang -std=c11 -D_DARWIN_C_SOURCE -O2 -mmacosx-version-min=11.0 "$HERE/speaker.c" -framework AudioToolbox -o "$TEMP/speaker"; then
        mv -f "$TEMP/speaker" "$SPEAKER"
    else
        echo "GIALLO: speaker build failed; modem remains available silently."
    fi
    rm -rf "$TEMP"
fi
if [[ -x "$SPEAKER" ]]; then
    export QORKMODEM_SPEAKER="$SPEAKER"
fi
exec "$PYTHON" "$HERE/qorkmodem.py" "$@" --engine "$BIN"
