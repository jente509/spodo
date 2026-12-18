<div align="center">

# 🎵 Spodo

**A sleek, high-performance desktop Spotify playlist, album, and track downloader with smart YouTube audio matching, full embedded metadata, cover art & synced lyrics across 6 formats, custom filename templates, and privacy-safe YouTube cookie handling.**

[![Version](https://img.shields.io/badge/Version-2.1-1DB954?style=for-the-badge)](https://github.com/jente509/spodo)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![CustomTkinter](https://img.shields.io/badge/GUI-CustomTkinter-8b5cf6?style=for-the-badge)](https://github.com/TomSchimansky/CustomTkinter)
[![Pair Programmed with Gemini](https://img.shields.io/badge/AI%20Assisted-Gemini-4285F4?style=for-the-badge&logo=google&logoColor=white)](https://deepmind.google/technologies/gemini/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=for-the-badge)](LICENSE)

[Features](#-key-features) • [Quickstart](#-quickstart) • [Shortcuts](#%EF%B8%8F-keyboard-shortcuts) • [Anti-Bot Bypass](#-preventing-youtube-bot-blocks) • [Troubleshooting](#-troubleshooting) • [Development](#-architecture--development)

---

</div>

> [!NOTE]
> <a name="-about"></a>
> ### ℹ️ Project Context
> **Full disclosure:** I am an IT student, not a full-time software developer. Frustrated by existing downloaders breaking or getting blocked by YouTube bot checks, I built Spodo together with **Google Gemini**, which assisted with the Python architecture, UI, and bug fixes.
>
> If you encounter any issues or have feature ideas, feel free to open a [GitHub Issue](https://github.com/jente509/spodo/issues)!

---

## ✨ Key Features

- **⚡ Virtualized Track Table**: Borderless, theme-matched table handling thousands of tracks instantaneously (`<300ms`, low Win32 handle usage) with sortable columns (`Title`, `Artist`, `Album`, `Duration`), live search, and pixel-aligned responsive columns from `800×600` to 4K fullscreen.
- **💾 Smart Local Library Detection & 1-Click Sync**: Instantly detects tracks already on disk across all 6 formats (`💾` up-to-date, `⬆️` upgradeable), provides status filter tabs (`All` | `Missing` | `Upgrade` | `Local` | `Failed`), 1-click `✨ Missing` and `⬆️ Upgrade` selection buttons, and live estimated download size (`~MB` / `~GB`).
- **⬆️ Cross-Format Quality & Format Upgrade (`⬆️ Upgrade`)**: Inspects existing library files across **all 6 formats** (`MP3`, `FLAC`, `OGG`, `OPUS`, `M4A`, `WAV`) via Mutagen (with 24 kbps VBR tolerance so valid 312–320k files aren't falsely re-downloaded). Highlights lower-quality or mismatched-format tracks with `⬆️`, adds an `Upgrade` filter tab and 1-click **⬆️ Upgrade (N)** button, and uses **atomic backup-and-restore** so existing tracks and `.lrc` lyrics are never lost if a download fails or is cancelled (with optional automatic removal of old-format files after a successful upgrade).
- **📥 Batch Multi-URL Import (`📥 Batch`)**: Paste multiple Spotify playlist, album, or track links (or load a `.txt` file) and merge them automatically with deduplication.
- **📊 Download History & Statistics (`📊`)**: All-time stats and searchable past download sessions with 1-click **Open Folder** (stored in `history.json`).
- **🔍 Track Details Inspector**: Double-click any track (or right-click → **Track Details**) for cover art, ISRC, expected filename, and local status.
- **🎛️ Audio Normalization (EBU R128), Speed Limit & Completion Sound**: Optional FFmpeg `loudnorm` volume balancing, configurable `yt-dlp` download speed limit (`1M`–`10M`), and subtle completion bell in Settings.
- **🎤 Synced & Plain Lyrics (LRCLIB)**: Automatic free lyrics lookup via [LRCLIB](https://lrclib.net/) (exact lookup with duration-aware search fallback and LRU caching), embedded directly into audio tags across all 6 formats (`USLT` for MP3/WAV, `LYRICS` for FLAC/OGG/OPUS, `©lyr` for M4A), plus optional `.lrc` sidecar files for synced lyrics players.
- **🗂️ Custom Filename Templates & Folder Control**: Pick from built-in presets or define custom placeholders (`{artists}`, `{title}`, `{album}`, `{album_artist}`, `{track_number:02d}`, `{disc_number}`, `{year}`) with a live filename preview in Settings, alongside toggles for playlist/album subfolders, `.m3u8` playlist export, and skip-existing.
- **🎨 Modern Desktop UI (Obsidian Dark / Snow Light)**:
  - **Collection Hero Banner** with anti-aliased rounded album/playlist cover artwork (via Pillow) and track/duration totals.
  - **Right-Click Track Context Menu**: Download a single track, inspect **Track Details**, select all tracks by the same artist, copy `Artist - Title` or Spotify link, or open directly in Spotify.
  - **Workflow Conveniences**: Recent Playlists history (`🕒 Recent`), 1-click UTF-8 CSV tracklist export, 1-click Paste & Auto-Fetch, collapsible Activity Log, Download Summary Banner, **Open Folder** shortcut, **1-Click Retry Failed**, live speed/ETA progress, and keyboard shortcuts.
  - **4-Tab Settings Dialog**: Organized into **Audio & Files**, **Lyrics & Tags**, **YouTube Auth**, and **Spotify & Theme** (Dark, Light, and System modes).
- **🎧 6 Audio Formats with Full Metadata & Cover Art**:
  - **MP3** (up to 320 kbps), **FLAC** (Lossless), **OGG** (Vorbis), **OPUS**, **M4A** (AAC), and **WAV**.
  - Automatically embeds **title, artists, album, album artist, release year, track & disc numbers, ISRC, high-resolution album artwork, and lyrics** across all supported formats.
- **⚡ Multi-Threaded Parallel Downloads**: Download 1 to 4 tracks concurrently via a thread-safe worker pool, complete with automatic duplicate detection and collision-safe file naming.
- **🎯 Smart YouTube Audio Matching**: Matches tracks using ISRC lookups combined with duration-aware and YouTube *Topic*-channel scoring to avoid live performances, remixes, lyrics videos, and music-video mismatches.
- **🎵 Fast Spotify Metadata Fetching**: Fetch tracks, albums, and playlists via public URLs, shortlinks (`spotify.link` / `spoti.fi`), or your connected Spotify account using a multi-tier pipeline (Spotify Web API + scraper + embed fallback).
- **🍪 Privacy-Safe YouTube Anti-Bot Bypass**:
  - Strictly filters cookies to **YouTube / Google domains only** before saving to an isolated file.
  - Supports manual `cookies.txt` import, direct browser synchronization (Firefox / macOS / Linux), or cookieless (`None`) mode.
  - Built-in **Connection Test** in Settings to verify YouTube access before starting a batch.
- **📦 FFmpeg Setup**: Automatically downloads and verifies (SHA-256 checksum) a standalone FFmpeg binary on **Windows**; on **macOS / Linux**, install FFmpeg via `brew` or `apt`.

---

## 🚀 Quickstart

### 1. Requirements
- **[Python 3.10 or higher](https://www.python.org/downloads/)**
- **FFmpeg**:
  - **Windows**: Handled automatically on first run (no manual installation required).
  - **macOS**: `brew install ffmpeg python-tk`
  - **Debian / Ubuntu**: `sudo apt install ffmpeg python3-venv python3-tk`

### 2. Clone Repository
```bash
git clone https://github.com/jente509/spodo.git
cd spodo
```

### 3. Launch
- **Windows**: Double-click `run.bat` or run:
  ```cmd
  run.bat
  ```
- **Linux / macOS**:
  ```bash
  ./run.sh
  ```

> [!TIP]
> **Keeping `yt-dlp` & dependencies up to date:**
> The launch scripts cache your installed environment so everyday startup is fast and works offline. Whenever YouTube changes its extraction rules (or after pulling new commits), run the launcher with `--update` to upgrade `yt-dlp` and all Python dependencies:
> - **Windows**: `run.bat --update`
> - **Linux / macOS**: `./run.sh --update`

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+L` | Focus the Spotify URL input bar |
| `Ctrl+Shift+V` | Paste Spotify URL from clipboard and auto-fetch |
| `Ctrl+F` | Focus the Live Track Filter search box |
| `Ctrl+A` | Select all currently visible tracks |
| `Ctrl+Shift+A` | Deselect all currently visible tracks |
| `Ctrl+,` | Open **Settings** |
| `Esc` | Clear active filter or close open dialog |

---

## ⚙️ Spotify API Credentials (Optional)

Spodo works out of the box in **Public Mode** for any public Spotify track, album, or playlist link — no developer account required.

To access your **private playlists** and **Liked Songs**:
1. Visit the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and create a free app.
2. Add the **Redirect URI**: `http://127.0.0.1:3001/api/callback`
3. Open **⚙ Settings ➜ Spotify & Theme** in Spodo and enter your **Client ID** and **Client Secret** (or place them in `.env`).

---

## 🍪 Preventing YouTube Bot Blocks

If YouTube challenges downloads with *"Sign in to confirm you’re not a bot"*, configure cookies under **⚙ Settings ➜ YouTube Auth** and click **Test Connection** to verify.

### Windows Users (Important: Chromium DPAPI Encryption)
Modern Chromium-based browsers on Windows (**Chrome, Edge, Brave, Opera, Vivaldi**) use **App-Bound Encryption (DPAPI)** that prevents external tools from directly decrypting their cookie databases.
- **Recommended on Windows**:
  1. Try **None (No Cookies)** first — many downloads work without cookies using the latest `yt-dlp`.
  2. If YouTube still requires sign-in, export your YouTube cookies to a Netscape-format `cookies.txt` file (e.g., via a reputable browser extension while signed into YouTube) and select **`file` (`cookies.txt`)** in Spodo Settings.
  3. Alternatively, **Firefox** on Windows does not use Chromium App-Bound Encryption and supports direct browser sync.

### macOS & Linux Users (and Firefox)
1. Open **⚙ Settings ➜ YouTube Auth**.
2. Select your browser (e.g., *Firefox*, *Chrome*, *Brave*, *Opera*, *Vivaldi*, *Edge*).
3. Click **Sync**. Spodo extracts **only YouTube / Google domain cookies** into an isolated cache file so downloads keep working even while your browser stays open.

---

## ⚡ Parallel Downloads & Speed

Under **⚙ Settings ➜ Audio & Files**, choose how many tracks download at the same time:

| Threads | Recommendation |
| :--- | :--- |
| **1 Thread** | Safest option if your IP is seeing YouTube rate limits or bot prompts. |
| **2–3 Threads** *(Recommended)* | Best balance of speed (up to 3× faster) and YouTube stream reliability. |
| **4 Threads** | Fastest for large playlists; occasional stream rate limits can be recovered with **1-Click Retry Failed**. |

---

## 📁 Configuration & Data Paths

Spodo stores its user configuration, download history, OAuth cache, isolated YouTube cookies, logs, and (on Windows) auto-downloaded FFmpeg binaries outside the repository so your settings survive updates:

| Platform | Data Directory |
| :--- | :--- |
| **Windows** | `~/.spodo/` or `%APPDATA%\spodo\` (e.g., `C:\Users\<You>\.spodo\` or `AppData\Roaming\spodo\`) |
| **macOS / Linux** | `~/.spodo/` |

Key files inside this directory:
- `config.json` — Saved UI preferences, output folder, format, bitrate, filename template, folder/skip/upgrade toggles, lyrics & `.lrc` options, EBU R128 normalization, speed limit, completion sound, thread count, M3U8 export, and recent playlist history.
- `history.json` — Persisted download history sessions and all-time statistics shown in the History & Statistics (`📊`) dialog.
- `youtube_cookies.txt` — Isolated YouTube-only cookies (if synced).
- `spodo.log` — Rotating application log for troubleshooting.
- `ffmpeg/` *(Windows)* — Auto-downloaded FFmpeg binaries.

---

## 🛠️ Troubleshooting

| Issue | Solution |
| :--- | :--- |
| **"Sign in to confirm you're not a bot"** | Run `run.bat --update` / `./run.sh --update` to get the latest `yt-dlp`. On Windows, use `cookies.txt` or `None` instead of Chrome/Edge/Brave direct sync. |
| **FFmpeg not found (macOS / Linux)** | Install via `brew install ffmpeg` (macOS) or `sudo apt install ffmpeg` (Debian/Ubuntu) and ensure it is on `PATH`. |
| **`tkinter` missing on Linux / macOS** | Install `python3-tk` (`sudo apt install python3-tk` or `brew install python-tk`). |
| **Python not found on Windows** | Install Python 3.10+ from [python.org](https://www.python.org/downloads/) and check **"Add python.exe to PATH"** (avoid the Microsoft Store alias stub). |
| **Some tracks failed in a large playlist** | Click **Retry Failed** to re-attempt only failed tracks without re-downloading completed files. |
| **Wrong song / live version downloaded** | Update `yt-dlp` via `--update`; Spodo prioritizes ISRC + Topic-channel + duration matches automatically. |

---

## 🧑‍💻 Architecture & Development

### Module Overview

| Module | Responsibility |
| :--- | :--- |
| `main.py` | CustomTkinter desktop GUI (Obsidian Dark / Snow Light), Hero Banner with Pillow cover art, virtualized track table with local library & upgrade detection (`⬆️ Upgrade`), Track Details inspector, Batch URL import, History & Statistics dialog, context menu, Recent URLs dialog, collapsible Activity Log, Download Summary Banner, and 4-tab Settings dialog. |
| `downloader.py` | Thread-safe parallel download manager, smart YouTube search & scoring, atomic backup-and-restore track upgrades (with optional old-format cleanup), custom filename template rendering, FFmpeg setup, optional EBU R128 (`loudnorm`) normalization and speed limiting, Mutagen metadata/artwork/lyrics tagging across all 6 formats, and M3U8 playlist export. |
| `lyrics.py` | Free LRCLIB lyrics client with exact lookup, duration-aware search fallback, thread-safe LRU caching, and atomic UTF-8 `.lrc` sidecar export. |
| `spotify_client.py` | Multi-tier Spotify fetcher (Spotipy Web API, scraper, embed fallback, and shortlink resolution). |
| `ui_helpers.py` | Pure, GUI-free UI utilities for track filtering/sorting, cross-format local library & Mutagen quality inspection (with 24 kbps VBR tolerance), size estimation, filename template validation & live preview, CSV export, ETA/progress math, cookie badges, and window geometry clamping. |
| `config.py` | Cross-platform config & data directory management (`~/.spodo` / `%APPDATA%\spodo`), backwards-compatible config loading, recent URL & download history (`history.json`) persistence, and rotating file logging. |
| `i18n.py` | Centralized English UI string catalog. |
| `tests/` | Automated `pytest` unit test suite covering config, downloader, lyrics, Spotify client, UI helpers, and strings. |

### Running Linter & Tests
Install development dependencies inside the virtual environment:

```bash
# Windows
venv\Scripts\python.exe -m pip install pytest ruff
venv\Scripts\python.exe -m ruff check .
venv\Scripts\python.exe -m pytest -q

# Linux / macOS
venv/bin/python -m pip install pytest ruff
venv/bin/python -m ruff check .
venv/bin/python -m pytest -q
```

---

<a name="-contributors"></a>
## 👥 Contributors

| Contributor | Role |
| :--- | :--- |
| **[Jente (@jente509)](https://github.com/jente509)** | Project Creator *(IT student)* |
| **[Gemini (Google DeepMind)](https://deepmind.google/technologies/gemini/)** | AI Code Architecture & Development |

---

## 📄 License

Distributed under the [MIT License](LICENSE).

<div align="center">
  <sub>Crafted because I wanted a downloader that works</sub>
</div>
