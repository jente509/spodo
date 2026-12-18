#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================"
echo "  Spodo - Spotify Playlist Downloader"
echo "============================================"
echo ""

# Parse arguments (--update forces dependency & yt-dlp upgrade)
FORCE_UPDATE=0
APP_ARGS=()
for arg in "$@"; do
    if [ "$arg" = "--update" ]; then
        FORCE_UPDATE=1
    else
        APP_ARGS+=("$arg")
    fi
done

# Check Python 3 installation
if ! command -v python3 >/dev/null 2>&1; then
    echo "[ERROR] python3 not found. Please install Python 3.10 or higher."
    echo "        Debian/Ubuntu: sudo apt install python3 python3-venv python3-tk"
    echo "        macOS (Homebrew): brew install python python-tk"
    exit 1
fi

# Verify Python >= 3.10
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY_VER="$(python3 --version 2>&1 || true)"
    echo "[ERROR] Python 3.10 or higher is required (found: ${PY_VER})."
    echo "        Install Python 3.10+ via your package manager or https://www.python.org/downloads/"
    exit 1
fi

# Check tkinter availability (non-fatal warning with platform hints)
if ! python3 -c 'import tkinter' >/dev/null 2>&1; then
    echo "[WARN] Python 'tkinter' module is not available; the desktop GUI requires it."
    echo "       Debian/Ubuntu: sudo apt install python3-tk"
    echo "       macOS (Homebrew): brew install python-tk"
    echo "       Fedora: sudo dnf install python3-tkinter"
fi

# Check FFmpeg availability (auto-download is Windows-only)
if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "[WARN] 'ffmpeg' not found on PATH. Audio conversion and tagging require FFmpeg."
    echo "       macOS (Homebrew): brew install ffmpeg"
    echo "       Debian/Ubuntu: sudo apt install ffmpeg"
    echo "       Arch: sudo pacman -S ffmpeg"
fi

# Create virtual environment if missing or incomplete
VENV_PY="$SCRIPT_DIR/venv/bin/python"
STAMP_FILE="$SCRIPT_DIR/venv/.requirements.stamp"

if [ ! -x "$VENV_PY" ]; then
    echo "[*] Creating virtual environment..."
    if ! python3 -m venv "$SCRIPT_DIR/venv"; then
        echo "[ERROR] Could not create virtual environment."
        echo "        On Debian/Ubuntu, install venv support with: sudo apt install python3-venv"
        exit 1
    fi
fi

# Stamp-based dependency installation & optional --update upgrade
# Always invoke "$VENV_PY" -m pip to remain safe when directory paths contain spaces.
if [ "$FORCE_UPDATE" -eq 1 ]; then
    echo "[*] Upgrading dependencies (including yt-dlp)..."
    if "$VENV_PY" -m pip install --upgrade -r requirements.txt --disable-pip-version-check; then
        cp requirements.txt "$STAMP_FILE"
    elif [ -f "$STAMP_FILE" ]; then
        echo "[WARN] Could not upgrade dependencies (offline?). Continuing with installed packages..."
    else
        echo "[ERROR] Failed to install dependencies."
        exit 1
    fi
elif [ ! -f "$STAMP_FILE" ] || ! cmp -s requirements.txt "$STAMP_FILE"; then
    echo "[*] Installing dependencies..."
    if "$VENV_PY" -m pip install -r requirements.txt --quiet --disable-pip-version-check; then
        cp requirements.txt "$STAMP_FILE"
    else
        echo "[ERROR] Failed to install dependencies. Check your internet connection and try again."
        exit 1
    fi
fi

# Copy .env.example to .env if .env does not exist
if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    if cp ".env.example" ".env"; then
        echo "[*] Copied .env.example to .env."
    fi
fi

echo "[*] Starting Spodo..."
echo ""
if [ ${#APP_ARGS[@]} -gt 0 ]; then
    exec "$VENV_PY" main.py "${APP_ARGS[@]}"
else
    exec "$VENV_PY" main.py
fi
