"""
Spodo - Download Engine.
Uses yt-dlp for YouTube / YouTube Music search & download, smart candidate
scoring, FFmpeg audio conversion, mutagen metadata tagging across all 6 formats,
secure YouTube-only cookie filtering, and M3U8 playlist export.
"""

from __future__ import annotations

import base64
import glob
import hashlib
import http.cookiejar
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import mutagen
import requests
import yt_dlp
from mutagen.flac import FLAC
from mutagen.flac import Picture as FLACPicture
from mutagen.id3 import APIC, TALB, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSRC, USLT
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE
from yt_dlp.cookies import YoutubeDLCookieJar
from yt_dlp.utils import DownloadCancelled, remove_terminal_sequences

import lyrics
from config import (
    CONFIG_DIR,
    DEFAULT_FILENAME_TEMPLATE,
    LOSSLESS_FORMATS,
    SUPPORTED_BROWSERS,
    SUPPORTED_FORMATS,
)
from i18n import t

logger = logging.getLogger("spodo.downloader")

FFMPEG_DIR = CONFIG_DIR / "ffmpeg"
SAVED_COOKIES_FILE = CONFIG_DIR / "youtube_cookies.txt"
SAVED_COOKIES_META_FILE = CONFIG_DIR / "youtube_cookies.meta.json"

# Windows: hide subprocess console windows
_CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_ALLOWED_COOKIE_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "google.com",
    "googlevideo.com",
)
_SUPPORTED_COOKIE_BROWSERS = frozenset((*SUPPORTED_BROWSERS, "safari"))

_YTDLP_CODEC_MAP: dict[str, str] = {
    "mp3": "mp3",
    "flac": "flac",
    "ogg": "vorbis",
    "opus": "opus",
    "m4a": "m4a",
    "wav": "wav",
}

_MAX_ALBUM_ART_BYTES = 10 * 1024 * 1024  # 10 MB
_ALBUM_ART_CACHE_MAX = 128
_MIN_VALID_AUDIO_BYTES = 1024

AUDIO_EXTENSIONS = tuple(f".{fmt}" for fmt in SUPPORTED_FORMATS)
BITRATE_UPGRADE_TOLERANCE_KBPS = 24

_FFMPEG_DOWNLOAD_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
_FFMPEG_SHA256_URL = f"{_FFMPEG_DOWNLOAD_URL}.sha256"

_TEMP_SUFFIXES = frozenset({".part", ".ytdl", ".temp"})


# ══════════════════════════════════════════════════════════════════
# FFmpeg detection & installation
# ══════════════════════════════════════════════════════════════════

def _ffmpeg_binary_names() -> tuple[str, str]:
    """Return platform-appropriate (ffmpeg, ffprobe) executable filenames."""
    if sys.platform == "win32":
        return "ffmpeg.exe", "ffprobe.exe"
    return "ffmpeg", "ffprobe"


def _has_valid_ffmpeg_pair(directory: Path) -> Path | None:
    """Return ffmpeg binary path if both ffmpeg and ffprobe exist and are non-empty."""
    ffmpeg_name, ffprobe_name = _ffmpeg_binary_names()
    ffmpeg_bin = directory / ffmpeg_name
    ffprobe_bin = directory / ffprobe_name
    try:
        if (
            ffmpeg_bin.is_file()
            and ffprobe_bin.is_file()
            and ffmpeg_bin.stat().st_size > 0
            and ffprobe_bin.stat().st_size > 0
        ):
            return ffmpeg_bin
    except OSError:
        pass
    return None


def _inject_ffmpeg_to_path(ffmpeg_bin_dir: Path) -> None:
    """Prepend *ffmpeg_bin_dir* to os.environ['PATH'] for the current process only."""
    try:
        dir_str = str(ffmpeg_bin_dir.resolve())
        current_path = os.environ.get("PATH", "")
        paths = [p for p in current_path.split(os.pathsep) if p]
        if dir_str not in paths:
            os.environ["PATH"] = dir_str + (os.pathsep + current_path if current_path else "")
    except Exception as exc:
        logger.debug("Could not update process PATH with %s: %s", ffmpeg_bin_dir, exc)


def find_ffmpeg() -> str | None:
    """Locate a valid ffmpeg + ffprobe pair in ~/.spodo/ffmpeg/, legacy dirs, or PATH."""
    local_bin = _has_valid_ffmpeg_pair(FFMPEG_DIR)
    if local_bin:
        _inject_ffmpeg_to_path(FFMPEG_DIR)
        return str(local_bin)

    legacy_dirs: list[Path | None] = [
        Path.home() / ".spooty" / "ffmpeg",
        (Path(os.getenv("APPDATA")) / "spooty" / "ffmpeg") if os.getenv("APPDATA") else None,
        (Path.home() / ".spodo" / "ffmpeg")
        if (Path.home() / ".spodo") != CONFIG_DIR
        else None,
    ]
    for leg_dir in legacy_dirs:
        if leg_dir:
            leg_bin = _has_valid_ffmpeg_pair(leg_dir)
            if leg_bin:
                _inject_ffmpeg_to_path(leg_dir)
                return str(leg_bin)

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        which_ffprobe = shutil.which("ffprobe")
        if which_ffprobe:
            return which_ffmpeg
        # Check sibling directory of ffmpeg binary
        _, ffprobe_name = _ffmpeg_binary_names()
        sibling_probe = Path(which_ffmpeg).parent / ffprobe_name
        if sibling_probe.is_file() and sibling_probe.stat().st_size > 0:
            return which_ffmpeg

    return None


def _fetch_expected_ffmpeg_sha256() -> str | None:
    """Fetch optional SHA-256 checksum for the gyan.dev FFmpeg release archive."""
    try:
        req = urllib.request.Request(_FFMPEG_SHA256_URL, headers={"User-Agent": "Spodo/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read(1024).decode("utf-8", errors="ignore").strip()
        match = re.search(r"\b([a-fA-F0-9]{64})\b", text)
        if match:
            return match.group(1).lower()
    except Exception as exc:
        logger.debug("Optional FFmpeg SHA-256 check unavailable: %s", exc)
    return None


def download_ffmpeg(on_log: Callable[[str], None] | None = None) -> str | None:
    """Download a static FFmpeg build to ~/.spodo/ffmpeg/ (Windows only)."""
    if sys.platform != "win32":
        if on_log:
            on_log("⚠️ Automatic FFmpeg download is only available on Windows.")
            on_log("   Please install FFmpeg manually: https://ffmpeg.org/download.html")
        return None

    FFMPEG_DIR.mkdir(parents=True, exist_ok=True)

    if on_log:
        on_log("⏳ Downloading FFmpeg (~80 MB)... this may take a moment.")

    tmp_zip_path: Path | None = None
    try:
        expected_sha256 = _fetch_expected_ffmpeg_sha256()

        req = urllib.request.Request(
            _FFMPEG_DOWNLOAD_URL, headers={"User-Agent": "Spodo/1.0"}
        )
        hasher = hashlib.sha256()
        with tempfile.NamedTemporaryFile(
            dir=FFMPEG_DIR, prefix=".ffmpeg_", suffix=".zip", delete=False
        ) as tmp_fh:
            tmp_zip_path = Path(tmp_fh.name)
            with urllib.request.urlopen(req, timeout=600) as response:
                total = int(response.headers.get("Content-Length") or 0)
                downloaded_bytes = 0
                chunk_size = 256 * 1024  # 256 KB streaming chunks
                last_pct = -10

                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    tmp_fh.write(chunk)
                    hasher.update(chunk)
                    downloaded_bytes += len(chunk)
                    if on_log and total > 0:
                        pct = int(downloaded_bytes / total * 100)
                        if pct >= last_pct + 10:
                            on_log(
                                f"   ⬇ {downloaded_bytes // (1024 * 1024)} MB / "
                                f"{total // (1024 * 1024)} MB ({pct}%)"
                            )
                            last_pct = pct

        if expected_sha256:
            actual_sha256 = hasher.hexdigest().lower()
            if actual_sha256 != expected_sha256:
                logger.error(
                    "FFmpeg archive SHA-256 mismatch: expected %s, got %s",
                    expected_sha256,
                    actual_sha256,
                )
                if on_log:
                    on_log("❌ FFmpeg download failed: SHA-256 checksum mismatch.")
                return None

        if on_log:
            on_log("📦 Extracting FFmpeg...")

        ffmpeg_name, ffprobe_name = _ffmpeg_binary_names()
        wanted = {ffmpeg_name, ffprobe_name}

        with zipfile.ZipFile(tmp_zip_path, "r") as zf:
            for member in zf.namelist():
                basename = os.path.basename(member)
                if basename in wanted:
                    target = FFMPEG_DIR / basename
                    tmp_bin = FFMPEG_DIR / f".{basename}.tmp"
                    try:
                        with zf.open(member) as src, open(tmp_bin, "wb") as dst:
                            shutil.copyfileobj(src, dst, length=256 * 1024)
                        os.replace(tmp_bin, target)
                    finally:
                        if tmp_bin.exists():
                            try:
                                tmp_bin.unlink(missing_ok=True)
                            except OSError:
                                pass

        installed = _has_valid_ffmpeg_pair(FFMPEG_DIR)
        if installed:
            _inject_ffmpeg_to_path(FFMPEG_DIR)
            if on_log:
                on_log(f"✅ FFmpeg installed and activated in {FFMPEG_DIR}")
            return str(installed)

        if on_log:
            on_log("❌ FFmpeg extraction failed — binaries not found in archive.")
        return None

    except Exception as exc:
        logger.warning("FFmpeg download failed: %s", exc)
        if on_log:
            on_log(f"❌ FFmpeg download failed: {exc}")
        return None
    finally:
        if tmp_zip_path is not None:
            try:
                tmp_zip_path.unlink(missing_ok=True)
            except OSError:
                pass


def ensure_ffmpeg(on_log: Callable[[str], None] | None = None) -> str | None:
    """Find FFmpeg or download it automatically. Returns binary path or None."""
    path = find_ffmpeg()
    if path:
        if on_log:
            on_log(f"✅ FFmpeg found: {path}")
        return path
    return download_ffmpeg(on_log)


# ══════════════════════════════════════════════════════════════════
# Pure helper functions
# ══════════════════════════════════════════════════════════════════

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_MAX_FILENAME_LEN = 140


def _safe_int(value: Any, default: int = 0) -> int:
    """Safely convert *value* to int, returning *default* on error."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _sanitize_filename(name: str) -> str:
    """
    Remove invalid path characters, cap length to 140 chars, strip trailing
    dots/spaces after truncation, and guard Windows reserved device stems
    even when followed by an extension (e.g. CON.txt -> _CON.txt).
    """
    raw = str(name) if name is not None else ""
    cleaned = _INVALID_CHARS.sub("", raw).strip(". ")
    if len(cleaned) > _MAX_FILENAME_LEN:
        cleaned = cleaned[:_MAX_FILENAME_LEN].rstrip(". ")
    if not cleaned:
        return "unknown"
    stem = cleaned.split(".", 1)[0].rstrip(" ").upper()
    if stem in _RESERVED_WIN_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def render_filename_template(
    track: dict[str, Any], template: str = DEFAULT_FILENAME_TEMPLATE
) -> str:
    """
    Render a track filename stem from *template* using safe metadata fields,
    falling back to '{artists} - {title}' on any formatting error and sanitizing
    the output for safe cross-platform filesystem usage.
    """
    title = str(track.get("name") or "Unknown")
    artists = str(track.get("artists") or "Unknown")
    album = str(track.get("album") or "")
    album_artist = str(track.get("album_artist") or track.get("artists") or "Unknown")
    track_number = _safe_int(track.get("track_number"))
    disc_number = _safe_int(track.get("disc_number"))
    year = str(track.get("release_date") or "")[:4]

    context: dict[str, Any] = {
        "title": title,
        "artists": artists,
        "album": album,
        "album_artist": album_artist,
        "track_number": track_number,
        "disc_number": disc_number,
        "year": year,
    }

    active_template = (
        template
        if isinstance(template, str) and template.strip()
        else DEFAULT_FILENAME_TEMPLATE
    )
    try:
        rendered = active_template.format_map(context)
    except (KeyError, ValueError, IndexError, TypeError):
        rendered = f"{artists} - {title}"

    if not isinstance(rendered, str) or not rendered.strip():
        rendered = f"{artists} - {title}"

    sanitized = _sanitize_filename(rendered)
    return sanitized or "unknown"


def _clean_ansi(text: str) -> str:
    """Strip ANSI escape sequences from text for clean UI display."""
    if not text:
        return ""
    try:
        text = remove_terminal_sequences(text)
    except Exception:
        pass
    return re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", text)


_SPEED_LIMIT_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*([kmg])(?:i?b(?:/s)?)?$", re.IGNORECASE
)
_SPEED_UNIT_MULTIPLIERS: dict[str, int] = {
    "k": 1024,
    "m": 1024 * 1024,
    "g": 1024 * 1024 * 1024,
}


def _extract_bitrate_number(bitrate: str, default: str = "320") -> str:
    """Safely parse numeric bitrate digits (e.g. '320k' -> '320', '192kbps' -> '192')."""
    match = re.search(r"(\d+)", str(bitrate or ""))
    return match.group(1) if match else default


def _parse_speed_limit_bytes(speed_limit: str) -> int | None:
    """
    Parse a download speed limit string (e.g. '1M', '5M', '500K') into bytes/sec.
    Returns None for 'unlimited', empty strings, non-positive values, or invalid inputs.
    """
    if not isinstance(speed_limit, str):
        return None
    cleaned = speed_limit.strip()
    if not cleaned or cleaned.lower() == "unlimited":
        return None
    match = _SPEED_LIMIT_RE.match(cleaned)
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    rate_bytes = int(amount * _SPEED_UNIT_MULTIPLIERS[unit])
    return rate_bytes if rate_bytes > 0 else None


def _resolve_output_dir(
    music_dir: str,
    folder_name: str = "",
    create_subfolder: bool = True,
) -> Path:
    """Resolve the target output directory matching Downloader's folder rules."""
    base_dir = Path(music_dir)
    if create_subfolder and isinstance(folder_name, str) and folder_name.strip():
        safe_folder = _sanitize_filename(folder_name) or "Downloads"
        return base_dir / safe_folder
    return base_dir


def get_track_expected_path(
    track: dict[str, Any],
    music_dir: str,
    folder_name: str = "",
    output_format: str = "mp3",
    filename_template: str = DEFAULT_FILENAME_TEMPLATE,
    create_subfolder: bool = True,
) -> Path:
    """Compute the exact target file Path for *track* matching Downloader's layout."""
    output_dir = _resolve_output_dir(music_dir, folder_name, create_subfolder)
    stem = render_filename_template(track, filename_template)
    ext = (output_format or "mp3").strip().lower().lstrip(".") or "mp3"
    return output_dir / f"{stem}.{ext}"


def find_existing_track_indices(
    tracks: list[dict[str, Any]],
    music_dir: str,
    folder_name: str = "",
    output_format: str = "mp3",
    filename_template: str = DEFAULT_FILENAME_TEMPLATE,
    create_subfolder: bool = True,
) -> set[int]:
    """
    Scan the target output directory once with os.scandir() and return the set of
    original indices in *tracks* whose target audio file already exists with size
    strictly greater than _MIN_VALID_AUDIO_BYTES.
    """
    if not tracks or not isinstance(music_dir, str) or not music_dir.strip():
        return set()

    output_dir = _resolve_output_dir(music_dir, folder_name, create_subfolder)
    if not output_dir.is_dir():
        return set()

    existing_sizes: dict[str, int] = {}
    try:
        with os.scandir(output_dir) as entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        folded = entry.name.casefold()
                        size = entry.stat().st_size
                        if size > existing_sizes.get(folded, -1):
                            existing_sizes[folded] = size
                except OSError:
                    continue
    except OSError:
        return set()

    if not existing_sizes:
        return set()

    ext = (output_format or "mp3").strip().lower().lstrip(".") or "mp3"
    seen_id_exists: dict[str, bool] = {}
    used_names: dict[str, int] = {}
    found_indices: set[int] = set()

    for orig_idx, trk in enumerate(tracks):
        if not isinstance(trk, dict):
            continue
        tid = str(trk.get("id") or "").strip()
        if tid and tid in seen_id_exists:
            if seen_id_exists[tid]:
                found_indices.add(orig_idx)
            continue

        base = render_filename_template(trk, filename_template)
        key = base.lower()

        if key not in used_names:
            used_names[key] = 1
            unique_name = base
        else:
            while True:
                used_names[key] += 1
                suffix = f" ({used_names[key]})"
                max_base = max(1, _MAX_FILENAME_LEN - len(suffix))
                candidate = _sanitize_filename(
                    f"{base[:max_base].rstrip('. ')}{suffix}"
                )
                if candidate.lower() not in used_names:
                    used_names[candidate.lower()] = 1
                    unique_name = candidate
                    break

        target_name = f"{unique_name}.{ext}".casefold()
        exists = existing_sizes.get(target_name, 0) > _MIN_VALID_AUDIO_BYTES
        if tid:
            seen_id_exists[tid] = exists
        if exists:
            found_indices.add(orig_idx)

    return found_indices


def _extract_media_flags(audio: Any) -> tuple[bool, bool]:
    """Detect embedded lyrics and cover art across all 6 supported audio formats."""
    has_lyrics = False
    has_cover = False
    if audio is None:
        return has_lyrics, has_cover

    # FLAC stores embedded cover art in audio.pictures
    if getattr(audio, "pictures", None):
        has_cover = True

    tags = getattr(audio, "tags", None)
    if tags is None:
        return has_lyrics, has_cover

    # ID3 tags (MP3, WAV): USLT for lyrics, APIC for cover art
    getall = getattr(tags, "getall", None)
    if callable(getall):
        try:
            uslt_frames = getall("USLT")
            if uslt_frames and any(
                bool(str(getattr(frame, "text", "") or "").strip())
                for frame in uslt_frames
            ):
                has_lyrics = True
        except Exception:
            pass
        try:
            if getall("APIC"):
                has_cover = True
        except Exception:
            pass

    # Mapping tags: VorbisComment (FLAC/OGG/OPUS), MP4Tags (M4A), or dict-like
    try:
        items = tags.items() if hasattr(tags, "items") else ()
    except Exception:
        items = ()

    for raw_key, value in items:
        if not isinstance(raw_key, str):
            continue
        lower_key = raw_key.lower()

        if not has_lyrics:
            if raw_key == "\xa9lyr" or lower_key == "lyrics":
                if isinstance(value, (list, tuple)):
                    has_lyrics = any(bool(str(v or "").strip()) for v in value)
                else:
                    has_lyrics = bool(str(value or "").strip())
            elif raw_key.startswith("USLT"):
                text = getattr(value, "text", value)
                has_lyrics = bool(str(text or "").strip())

        if not has_cover and (
            raw_key == "covr"
            or lower_key == "metadata_block_picture"
            or raw_key.startswith("APIC")
        ):
            has_cover = bool(value)

    return has_lyrics, has_cover


def inspect_audio_file(file_path: Path) -> dict[str, Any]:
    """
    Inspect an existing local audio file with mutagen and return format, bitrate,
    sample rate, lossless flag, size, embedded lyrics/cover status, and corruption
    state. Never raises on unreadable, missing, or corrupt files.
    """
    path = Path(file_path)
    ext_fmt = path.suffix.lstrip(".").lower()
    is_lossless = ext_fmt in LOSSLESS_FORMATS
    size_bytes = 0
    bitrate_kbps = 0
    sample_rate = 0
    has_lyrics = False
    has_cover = False
    audio: Any = None

    try:
        if not path.is_file():
            return {
                "path": path,
                "format": ext_fmt,
                "bitrate_kbps": 0,
                "sample_rate": 0,
                "is_lossless": is_lossless,
                "size_bytes": 0,
                "has_lyrics": False,
                "has_cover": False,
                "corrupt": True,
            }
        size_bytes = path.stat().st_size
    except OSError:
        return {
            "path": path,
            "format": ext_fmt,
            "bitrate_kbps": 0,
            "sample_rate": 0,
            "is_lossless": is_lossless,
            "size_bytes": 0,
            "has_lyrics": False,
            "has_cover": False,
            "corrupt": True,
        }

    try:
        audio = mutagen.File(path)
    except Exception:
        audio = None

    if audio is not None:
        info = getattr(audio, "info", None)
        if info is not None:
            try:
                raw_bitrate = getattr(info, "bitrate", 0)
                if isinstance(raw_bitrate, (int, float)) and raw_bitrate > 0:
                    bitrate_kbps = round(raw_bitrate / 1000)
            except Exception:
                bitrate_kbps = 0
            try:
                raw_sr = _safe_int(getattr(info, "sample_rate", 0), 0)
                sample_rate = max(0, raw_sr)
            except Exception:
                sample_rate = 0

        try:
            has_lyrics, has_cover = _extract_media_flags(audio)
        except Exception:
            has_lyrics, has_cover = False, False

    corrupt = (size_bytes <= _MIN_VALID_AUDIO_BYTES) or (audio is None)
    return {
        "path": path,
        "format": ext_fmt,
        "bitrate_kbps": bitrate_kbps,
        "sample_rate": sample_rate,
        "is_lossless": is_lossless,
        "size_bytes": size_bytes,
        "has_lyrics": has_lyrics,
        "has_cover": has_cover,
        "corrupt": corrupt,
    }


def is_track_upgradeable(
    existing_info: dict[str, Any],
    target_format: str,
    target_bitrate: str = "320k",
) -> tuple[bool, str]:
    """
    Determine whether an inspected local audio file should be upgraded to
    *target_format* and *target_bitrate*. Returns (upgradeable, reason).
    """
    target_fmt = (target_format or "mp3").strip().lower().lstrip(".") or "mp3"
    existing_fmt = str(existing_info.get("format") or "").strip().lower().lstrip(".")
    existing_kbps = _safe_int(existing_info.get("bitrate_kbps"), 0)
    target_is_lossless = target_fmt in LOSSLESS_FORMATS
    target_kbps = int(_extract_bitrate_number(target_bitrate))

    if (
        existing_info.get("corrupt")
        or _safe_int(existing_info.get("size_bytes"), 0) <= _MIN_VALID_AUDIO_BYTES
    ):
        return True, "Incomplete / corrupt file"

    if existing_fmt and existing_fmt != target_fmt:
        src_desc = f"{existing_fmt.upper()}" + (
            ""
            if existing_info.get("is_lossless")
            else (f" {existing_kbps}k" if existing_kbps > 0 else "")
        )
        dst_desc = f"{target_fmt.upper()}" + (
            "" if target_is_lossless else f" {target_kbps}k"
        )
        return True, f"{src_desc} \u2192 {dst_desc}"

    if (
        not target_is_lossless
        and existing_kbps > 0
        and existing_kbps < (target_kbps - BITRATE_UPGRADE_TOLERANCE_KBPS)
    ):
        return True, f"{existing_kbps}k \u2192 {target_kbps}k"

    return False, "Up to date"


_TRACK_NUM_PREFIX_RE = re.compile(r"^\d{1,3}\s*[-._]\s*")


def _index_audio_file(by_stem: dict[str, list[Path]], entry_path: Path) -> None:
    """Index an audio file under its stem and optional track-number-stripped stem."""
    stem_key = entry_path.stem.casefold()
    by_stem.setdefault(stem_key, []).append(entry_path)
    stripped = _TRACK_NUM_PREFIX_RE.sub("", entry_path.stem).strip().casefold()
    if stripped and stripped != stem_key:
        by_stem.setdefault(stripped, []).append(entry_path)


def scan_local_tracks(
    tracks: list[dict[str, Any]],
    music_dir: str,
    folder_name: str = "",
    output_format: str = "mp3",
    bitrate: str = "320k",
    filename_template: str = DEFAULT_FILENAME_TEMPLATE,
    create_subfolder: bool = True,
    *,
    scan_all_subfolders: bool = True,
) -> dict[int, dict[str, Any]]:
    """
    Scan the target output directory — and optionally all subfolders inside
    ``music_dir`` — across all supported audio extensions, inspect matched tracks,
    and determine upgrade eligibility.

    Exact matches inside the target output folder take priority over matches found
    in sibling/other subfolders of ``music_dir``.
    Returns a mapping of original track index -> inspection dict with
    'upgradeable', 'reason', 'in_target_folder', and 'relative_folder' fields.
    """
    if not tracks or not isinstance(music_dir, str) or not music_dir.strip():
        return {}

    music_root = Path(music_dir)
    output_dir = _resolve_output_dir(music_dir, folder_name, create_subfolder)
    target_exists = output_dir is not None and output_dir.is_dir()
    root_exists = music_root.is_dir()

    if not target_exists and not (scan_all_subfolders and root_exists):
        return {}

    target_by_stem: dict[str, list[Path]] = {}
    library_by_stem: dict[str, list[Path]] = {}

    if target_exists and output_dir is not None:
        try:
            with os.scandir(output_dir) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file():
                            continue
                        if ".spodo_upgrade_bak." in entry.name:
                            continue
                        entry_path = Path(entry.path)
                        if entry_path.suffix.lower() not in AUDIO_EXTENSIONS:
                            continue
                        _index_audio_file(target_by_stem, entry_path)
                    except OSError:
                        continue
        except OSError:
            pass

    if scan_all_subfolders and root_exists:
        resolved_target: Path | None = None
        if target_exists and output_dir is not None:
            try:
                resolved_target = output_dir.resolve()
            except OSError:
                resolved_target = output_dir
        try:
            for dirpath, dirnames, filenames in os.walk(music_root):
                # Skip hidden directories (e.g. .git, .spodo)
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                cur_dir = Path(dirpath)
                if resolved_target is not None:
                    try:
                        if cur_dir.resolve() == resolved_target:
                            continue
                    except OSError:
                        pass
                for fname in filenames:
                    if ".spodo_upgrade_bak." in fname:
                        continue
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in AUDIO_EXTENSIONS:
                        continue
                    _index_audio_file(library_by_stem, cur_dir / fname)
        except OSError:
            pass

    if not target_by_stem and not library_by_stem:
        return {}

    target_fmt = (output_format or "mp3").strip().lower().lstrip(".") or "mp3"

    def _candidate_priority(p: Path) -> tuple[int, int, int]:
        fmt = p.suffix.lstrip(".").lower()
        is_target = 1 if fmt == target_fmt else 0
        is_lossless = 1 if fmt in LOSSLESS_FORMATS else 0
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        return (is_target, is_lossless, size)

    seen_id_result: dict[str, dict[str, Any] | None] = {}
    used_names: dict[str, int] = {}
    results: dict[int, dict[str, Any]] = {}

    for orig_idx, trk in enumerate(tracks):
        if not isinstance(trk, dict):
            continue
        tid = str(trk.get("id") or "").strip()
        if tid and tid in seen_id_result:
            cached = seen_id_result[tid]
            if cached is not None:
                results[orig_idx] = dict(cached)
            continue

        base = render_filename_template(trk, filename_template)
        key = base.lower()

        if key not in used_names:
            used_names[key] = 1
            unique_name = base
        else:
            while True:
                used_names[key] += 1
                suffix = f" ({used_names[key]})"
                max_base = max(1, _MAX_FILENAME_LEN - len(suffix))
                candidate = _sanitize_filename(
                    f"{base[:max_base].rstrip('. ')}{suffix}"
                )
                if candidate.lower() not in used_names:
                    used_names[candidate.lower()] = 1
                    unique_name = candidate
                    break

        candidate_keys = [unique_name.casefold()]
        if filename_template != DEFAULT_FILENAME_TEMPLATE:
            canonical = render_filename_template(trk, DEFAULT_FILENAME_TEMPLATE).casefold()
            if canonical and canonical not in candidate_keys:
                candidate_keys.append(canonical)

        matches: list[Path] | None = None
        in_target_folder = False
        for ckey in candidate_keys:
            found = target_by_stem.get(ckey)
            if found:
                matches = found
                in_target_folder = True
                break
        if not matches and library_by_stem:
            for ckey in candidate_keys:
                found = library_by_stem.get(ckey)
                if found:
                    matches = found
                    in_target_folder = False
                    break

        if matches:
            chosen_path = max(matches, key=_candidate_priority)
            info = inspect_audio_file(chosen_path)
            upgradeable, reason = is_track_upgradeable(info, target_fmt, bitrate)
            try:
                rel_parent = chosen_path.parent.relative_to(music_root)
                rel_folder = "" if str(rel_parent) == "." else str(rel_parent)
            except ValueError:
                rel_folder = chosen_path.parent.name
            entry_info: dict[str, Any] = {
                **info,
                "upgradeable": upgradeable,
                "reason": reason,
                "in_target_folder": in_target_folder,
                "relative_folder": rel_folder,
            }
            results[orig_idx] = entry_info
            if tid:
                seen_id_result[tid] = entry_info
        elif tid:
            seen_id_result[tid] = None

    return results


def _detect_image_mime(data: bytes | None) -> str:
    """Sniff image MIME type from magic bytes (PNG, JPEG, WebP, GIF)."""
    if not data or len(data) < 4:
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/jpeg"


def _find_js_runtime() -> dict:
    """Detect whether Node.js, Deno, or Bun is available for yt-dlp JS challenges."""
    for bin_name in ("node", "deno", "bun"):
        which = shutil.which(bin_name)
        if which:
            return {bin_name: {}}
    if sys.platform == "win32":
        for cand in (
            Path(r"C:\Program Files\nodejs\node.exe"),
            Path(r"C:\Program Files (x86)\nodejs\node.exe"),
        ):
            if cand.exists():
                return {"node": {"path": str(cand)}}
    return {}


def _generate_candidate_queries(
    artists: str, title: str, isrc: str = ""
) -> list[str]:
    """Generate ordered candidate search queries for YouTube Music and YouTube."""
    queries: list[str] = []

    clean_isrc = (isrc or "").strip()
    if clean_isrc:
        queries.append(f"ytsearch5:{clean_isrc}")

    main_query = f"{artists} - {title}".strip()
    encoded = urllib.parse.quote_plus(main_query)
    queries.extend(
        [
            f"https://music.youtube.com/search?q={encoded}#songs",
            f"ytsearch5:{main_query} audio",
            f"ytsearch5:{main_query}",
        ]
    )

    clean_title = re.sub(r"\(.*?\)|\[.*?\]", "", title or "").strip()
    clean_title = re.sub(
        r"\s*-\s*(?:remaster(?:ed)?(?:\s*\d+)?|bonus(?:\s*track)?|"
        r"from\s+.*?|single\s*version|original\s*version).*$",
        "",
        clean_title,
        flags=re.IGNORECASE,
    ).strip()
    if clean_title and clean_title.lower() != (title or "").lower():
        clean_query = f"{artists} - {clean_title}".strip()
        clean_encoded = urllib.parse.quote_plus(clean_query)
        queries.extend(
            [
                f"https://music.youtube.com/search?q={clean_encoded}#songs",
                f"ytsearch5:{clean_query} audio",
                f"ytsearch5:{clean_query}",
            ]
        )

    seen: set[str] = set()
    unique_queries: list[str] = []
    for q in queries:
        if q not in seen:
            seen.add(q)
            unique_queries.append(q)
    return unique_queries


_STRONG_PENALTY_KEYWORDS = (
    "live",
    "remix",
    "cover",
    "karaoke",
    "instrumental",
    "slowed",
    "reverb",
    "nightcore",
    "8d",
    "sped up",
    "speed up",
    "reaction",
    "tutorial",
)
_MODERATE_PENALTY_KEYWORDS = (
    "official video",
    "music video",
    "lyric video",
    "acoustic",
)


def _has_keyword(text: str, keyword: str) -> bool:
    """Return True if *keyword* occurs as a whole word/phrase in *text*."""
    return bool(re.search(rf"\b{re.escape(keyword)}\b", text, re.IGNORECASE))


def _score_youtube_candidate(entry: dict, track: dict) -> float:
    """
    Score a yt-dlp search candidate against Spotify track metadata.
    Higher scores indicate better matches (duration proximity, official/Topic
    channels, and absence of unwanted variants like live/remix/slowed/karaoke).
    """
    if not isinstance(entry, dict):
        return -1000.0

    # Strongly reject live streams or upcoming premieres
    if entry.get("is_live") or entry.get("live_status") in ("is_live", "is_upcoming"):
        return -1000.0

    score = 0.0
    entry_title = str(entry.get("title") or "").lower()
    channel = str(entry.get("channel") or entry.get("uploader") or "").lower()
    description = str(entry.get("description") or "").lower()

    track_name = str(track.get("name") or "").strip().lower()
    track_album = str(track.get("album") or "").strip().lower()
    track_artists = str(track.get("artists") or "").strip().lower()
    primary_artist = track_artists.split(",", 1)[0].strip() if track_artists else ""
    reference_text = f"{track_name} {track_album}"

    # 1. Duration proximity
    target_ms = _safe_int(track.get("duration_ms"), 0)
    target_sec = target_ms / 1000.0 if target_ms > 0 else 0.0
    cand_sec = entry.get("duration")
    if target_sec > 0 and isinstance(cand_sec, (int, float)) and cand_sec > 0:
        diff = abs(float(cand_sec) - target_sec)
        if diff <= 3:
            score += 40.0
        elif diff <= 8:
            score += 30.0
        elif diff <= 15:
            score += 18.0
        elif diff <= 30:
            score += 5.0
        elif diff <= 60:
            score -= 20.0
        else:
            score -= 80.0 + min((diff - 60.0) * 0.5, 120.0)

    # 2. Official / Topic / YouTube Music channel bonuses
    if channel.endswith("- topic") or "auto-generated by youtube" in description:
        score += 35.0
    elif "vevo" in channel or "official" in channel:
        score += 12.0

    if "official audio" in entry_title or "provided to youtube" in description:
        score += 15.0

    # 3. Title / artist overlap
    if track_name and track_name in entry_title:
        score += 15.0
    if primary_artist and (primary_artist in channel or primary_artist in entry_title):
        score += 10.0

    # 4. Penalize unwanted variants unless explicitly part of the Spotify title/album
    for kw in _STRONG_PENALTY_KEYWORDS:
        if _has_keyword(entry_title, kw) and not _has_keyword(reference_text, kw):
            score -= 35.0

    for kw in _MODERATE_PENALTY_KEYWORDS:
        if _has_keyword(entry_title, kw) and not _has_keyword(reference_text, kw):
            score -= 15.0

    return score


def _is_bot_or_rate_limit_error(err_text: str) -> bool:
    """Return True if *err_text* indicates a YouTube bot-block or HTTP 429 rate limit."""
    lower = (err_text or "").lower()
    patterns = (
        "sign in to confirm you're not a bot",
        "sign in to confirm you\u2019re not a bot",
        "confirm you're not a bot",
        "confirm you\u2019re not a bot",
        "http error 429",
        "too many requests",
    )
    return any(p in lower for p in patterns)


# ══════════════════════════════════════════════════════════════════
# Album art caching & metadata tagging (all 6 formats)
# ══════════════════════════════════════════════════════════════════

_DEFAULT_HTTP_SESSION = requests.Session()


def _fetch_album_art(
    url: str,
    cache: OrderedDict[str, bytes],
    lock: threading.Lock | None = None,
    session: requests.Session | None = None,
    inflight: dict[str, threading.Event] | None = None,
) -> bytes | None:
    """
    Download album cover bytes with bounded LRU caching (max 128 entries),
    per-URL deduplication (no thundering herd), image/* Content-Type and
    <= 10 MB validation, and NO negative caching on transient failures.
    """
    if not url or not isinstance(url, str):
        return None

    wait_event: threading.Event | None = None
    own_event: threading.Event | None = None

    if lock is not None:
        with lock:
            if url in cache:
                cache.move_to_end(url)
                return cache[url]
            if inflight is not None:
                if url in inflight:
                    wait_event = inflight[url]
                else:
                    own_event = threading.Event()
                    inflight[url] = own_event
    elif url in cache:
        if isinstance(cache, OrderedDict):
            cache.move_to_end(url)
        return cache[url]

    if wait_event is not None:
        wait_event.wait(timeout=20)
        if lock is not None:
            with lock:
                if url in cache:
                    cache.move_to_end(url)
                    return cache[url]
        return None

    http = session or _DEFAULT_HTTP_SESSION
    art_bytes: bytes | None = None
    try:
        with http.get(url, timeout=15, stream=True) as resp:
            if resp.status_code == 200:
                content_type = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if content_type.startswith("image/"):
                    content_length = _safe_int(resp.headers.get("Content-Length"), 0)
                    if content_length <= _MAX_ALBUM_ART_BYTES:
                        buf = bytearray()
                        exceeded = False
                        for chunk in resp.iter_content(chunk_size=65536):
                            if not chunk:
                                continue
                            buf.extend(chunk)
                            if len(buf) > _MAX_ALBUM_ART_BYTES:
                                exceeded = True
                                break
                        if not exceeded and len(buf) > 0:
                            art_bytes = bytes(buf)
    except Exception as exc:
        logger.debug("Album art fetch failed for %s: %s", url, exc)
    finally:
        if lock is not None:
            with lock:
                if art_bytes is not None:
                    cache[url] = art_bytes
                    if isinstance(cache, OrderedDict):
                        cache.move_to_end(url)
                        while len(cache) > _ALBUM_ART_CACHE_MAX:
                            cache.popitem(last=False)
                if inflight is not None and own_event is not None:
                    inflight.pop(url, None)
                    own_event.set()
        elif art_bytes is not None:
            cache[url] = art_bytes
            if isinstance(cache, OrderedDict):
                cache.move_to_end(url)
                while len(cache) > _ALBUM_ART_CACHE_MAX:
                    cache.popitem(last=False)

    return art_bytes


def _save_mutagen_with_retry(audio: Any, filepath: Path, **save_kwargs: Any) -> None:
    """Save mutagen tags with short retries for transient antivirus/OS locks."""
    delays = (0.2, 0.5)
    for attempt in range(len(delays) + 1):
        try:
            audio.save(**save_kwargs)
            return
        except (PermissionError, OSError) as exc:
            if attempt < len(delays):
                time.sleep(delays[attempt])
            else:
                logger.warning("Could not save tags for %s: %s", filepath, exc)
        except Exception as exc:
            logger.warning("Unexpected tagging error for %s: %s", filepath, exc)
            return


def _apply_id3_tags(
    tags: Any,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Populate standard ID3 frames (shared by MP3 and WAV)."""
    tags.add(TIT2(encoding=3, text=str(track.get("name") or "")))
    tags.add(TPE1(encoding=3, text=str(track.get("artists") or "")))
    tags.add(TALB(encoding=3, text=str(track.get("album") or "")))

    album_artist = track.get("album_artist")
    if album_artist:
        tags.add(TPE2(encoding=3, text=str(album_artist)))

    tn = _safe_int(track.get("track_number"), 0)
    total = _safe_int(track.get("total_tracks"), 0)
    if tn > 0:
        trck_val = f"{tn}/{total}" if total > 0 else str(tn)
        tags.add(TRCK(encoding=3, text=trck_val))

    disc = _safe_int(track.get("disc_number"), 0)
    if disc > 0:
        tags.add(TPOS(encoding=3, text=str(disc)))

    rd = track.get("release_date")
    if rd:
        tags.add(TDRC(encoding=3, text=str(rd)))

    isrc = track.get("isrc")
    if isrc:
        tags.add(TSRC(encoding=3, text=str(isrc)))

    if lyrics_text:
        tags.delall("USLT")
        tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics_text))

    if art_data:
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime=_detect_image_mime(art_data),
                type=3,
                desc="Cover",
                data=art_data,
            )
        )


def _tag_mp3(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write ID3v2.3 tags, lyrics, and album art to an MP3 file."""
    try:
        audio = MP3(filepath)
    except Exception as exc:
        logger.warning("Failed to open MP3 %s for tagging: %s", filepath, exc)
        return
    if audio.tags is None:
        audio.add_tags()
    _apply_id3_tags(audio.tags, track, art_data, lyrics_text=lyrics_text)
    _save_mutagen_with_retry(audio, filepath, v2_version=3)


def _tag_wav(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write ID3 tags, lyrics, and album art to a WAV file."""
    try:
        audio = WAVE(filepath)
    except Exception as exc:
        logger.warning("Failed to open WAV %s for tagging: %s", filepath, exc)
        return
    if audio.tags is None:
        audio.add_tags()
    _apply_id3_tags(audio.tags, track, art_data, lyrics_text=lyrics_text)
    _save_mutagen_with_retry(audio, filepath)


def _apply_vorbis_fields(
    audio: Any,
    track: dict,
    lyrics_text: str = "",
) -> None:
    """Populate VorbisComment fields shared by FLAC, OGG Vorbis, and Opus."""
    audio["TITLE"] = str(track.get("name") or "")
    audio["ARTIST"] = str(track.get("artists") or "")
    audio["ALBUM"] = str(track.get("album") or "")

    album_artist = track.get("album_artist")
    if album_artist:
        audio["ALBUMARTIST"] = str(album_artist)

    tn = _safe_int(track.get("track_number"), 0)
    if tn > 0:
        audio["TRACKNUMBER"] = str(tn)

    total = _safe_int(track.get("total_tracks"), 0)
    if total > 0:
        audio["TRACKTOTAL"] = str(total)

    disc = _safe_int(track.get("disc_number"), 0)
    if disc > 0:
        audio["DISCNUMBER"] = str(disc)

    rd = track.get("release_date")
    if rd:
        audio["DATE"] = str(rd)

    isrc = track.get("isrc")
    if isrc:
        audio["ISRC"] = str(isrc)

    if lyrics_text:
        audio["LYRICS"] = lyrics_text


def _build_flac_picture(art_data: bytes) -> FLACPicture:
    """Create a mutagen FLACPicture block with sniffed MIME type."""
    pic = FLACPicture()
    pic.type = 3
    pic.mime = _detect_image_mime(art_data)
    pic.desc = "Cover"
    pic.data = art_data
    return pic


def _tag_flac(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write VorbisComment tags, lyrics, and FLAC picture block to a FLAC file."""
    try:
        audio = FLAC(filepath)
    except Exception as exc:
        logger.warning("Failed to open FLAC %s for tagging: %s", filepath, exc)
        return
    _apply_vorbis_fields(audio, track, lyrics_text=lyrics_text)
    if art_data:
        audio.clear_pictures()
        audio.add_picture(_build_flac_picture(art_data))
    _save_mutagen_with_retry(audio, filepath)


def _tag_ogg_vorbis(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write VorbisComment tags, lyrics, and METADATA_BLOCK_PICTURE to an OGG Vorbis file."""
    try:
        audio = OggVorbis(filepath)
    except Exception as exc:
        logger.warning("Failed to open OGG %s for tagging: %s", filepath, exc)
        return
    _apply_vorbis_fields(audio, track, lyrics_text=lyrics_text)
    if art_data:
        encoded = base64.b64encode(_build_flac_picture(art_data).write()).decode("ascii")
        audio["METADATA_BLOCK_PICTURE"] = [encoded]
    _save_mutagen_with_retry(audio, filepath)


def _tag_ogg_opus(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write VorbisComment tags, lyrics, and METADATA_BLOCK_PICTURE to an Opus file."""
    try:
        audio = OggOpus(filepath)
    except Exception as exc:
        logger.warning("Failed to open Opus %s for tagging: %s", filepath, exc)
        return
    _apply_vorbis_fields(audio, track, lyrics_text=lyrics_text)
    if art_data:
        encoded = base64.b64encode(_build_flac_picture(art_data).write()).decode("ascii")
        audio["METADATA_BLOCK_PICTURE"] = [encoded]
    _save_mutagen_with_retry(audio, filepath)


def _tag_m4a(
    filepath: Path,
    track: dict,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Write MP4 atoms, lyrics, and PNG/JPEG cover art to an M4A/AAC file."""
    try:
        audio = MP4(filepath)
    except Exception as exc:
        logger.warning("Failed to open M4A %s for tagging: %s", filepath, exc)
        return
    audio["\xa9nam"] = [str(track.get("name") or "")]
    audio["\xa9ART"] = [str(track.get("artists") or "")]
    audio["\xa9alb"] = [str(track.get("album") or "")]

    album_artist = track.get("album_artist")
    if album_artist:
        audio["aART"] = [str(album_artist)]

    rd = track.get("release_date")
    if rd:
        audio["\xa9day"] = [str(rd)]

    tn = _safe_int(track.get("track_number"), 0)
    total = _safe_int(track.get("total_tracks"), 0)
    if tn > 0:
        audio["trkn"] = [(tn, total)]

    disc = _safe_int(track.get("disc_number"), 0)
    if disc > 0:
        audio["disk"] = [(disc, 0)]

    if lyrics_text:
        audio["\xa9lyr"] = [lyrics_text]

    if art_data:
        mime = _detect_image_mime(art_data)
        img_fmt = (
            MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
        )
        audio["covr"] = [MP4Cover(art_data, imageformat=img_fmt)]

    _save_mutagen_with_retry(audio, filepath)


def _tag_file(
    filepath: Path,
    track: dict,
    fmt: str,
    art_data: bytes | None,
    lyrics_text: str = "",
) -> None:
    """Dispatch metadata tagging for all 6 supported audio formats."""
    taggers: dict[str, Callable[[Path, dict, bytes | None, str], None]] = {
        "mp3": _tag_mp3,
        "flac": _tag_flac,
        "m4a": _tag_m4a,
        "ogg": _tag_ogg_vorbis,
        "opus": _tag_ogg_opus,
        "wav": _tag_wav,
    }
    tagger = taggers.get((fmt or "").lower())
    if tagger:
        tagger(filepath, track, art_data, lyrics_text)


# ══════════════════════════════════════════════════════════════════
# M3U8 Playlist Export
# ══════════════════════════════════════════════════════════════════

def write_m3u8_playlist(
    output_dir: Path,
    playlist_name: str,
    entries: list[Any],
) -> Path | None:
    """
    Write a UTF-8 extended M3U8 playlist file with #EXTINF lines and relative filenames.
    Accepts entries as (track_dict, filename_or_path), track dicts with 'filename'/'path',
    or (duration_sec, display_title, relative_filename) tuples.
    """
    if not entries:
        return None

    lines = ["#EXTM3U"]
    for entry in entries:
        dur_sec = -1
        display = ""
        rel_file = ""

        if isinstance(entry, dict):
            dur_ms = _safe_int(entry.get("duration_ms"), 0)
            dur_sec = dur_ms // 1000 if dur_ms > 0 else _safe_int(entry.get("duration"), -1)
            artists = str(entry.get("artists") or "Unknown").strip()
            title = str(entry.get("name") or entry.get("title") or "Unknown").strip()
            display = f"{artists} - {title}"
            raw_file = entry.get("filename") or entry.get("file") or entry.get("path") or ""
            rel_file = Path(raw_file).name if raw_file else ""
        elif (
            isinstance(entry, (tuple, list))
            and len(entry) == 2
            and isinstance(entry[0], dict)
        ):
            trk, fname = entry
            dur_ms = _safe_int(trk.get("duration_ms"), 0)
            dur_sec = dur_ms // 1000 if dur_ms > 0 else -1
            artists = str(trk.get("artists") or "Unknown").strip()
            title = str(trk.get("name") or "Unknown").strip()
            display = f"{artists} - {title}"
            rel_file = Path(fname).name if fname else ""
        elif isinstance(entry, (tuple, list)) and len(entry) == 3:
            dur_sec = _safe_int(entry[0], -1)
            display = str(entry[1]).strip()
            rel_file = Path(entry[2]).name if entry[2] else ""
        else:
            continue

        if not rel_file:
            continue
        safe_display = display.replace("\r", " ").replace("\n", " ")
        lines.append(f"#EXTINF:{dur_sec},{safe_display}")
        lines.append(rel_file)

    if len(lines) <= 1:
        return None

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_playlist = _sanitize_filename(playlist_name) or "playlist"
    m3u8_path = out_dir / f"{safe_playlist}.m3u8"

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=out_dir,
            prefix=".playlist_",
            suffix=".m3u8.tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            tmp_fh.write("\n".join(lines) + "\n")
        os.replace(tmp_path, m3u8_path)
        return m3u8_path
    except OSError as exc:
        logger.warning("Failed to write M3U8 playlist %s: %s", m3u8_path, exc)
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return None


# ══════════════════════════════════════════════════════════════════
# YouTube Cookie Management (Strict Domain Filtering + Atomic Save)
# ══════════════════════════════════════════════════════════════════

def _is_allowed_cookie_domain(domain: str) -> bool:
    """Return True if *domain* is YouTube/Google or a subdomain thereof."""
    cleaned = (domain or "").strip().lower().lstrip(".")
    if not cleaned:
        return False
    return any(
        cleaned == allowed or cleaned.endswith(f".{allowed}")
        for allowed in _ALLOWED_COOKIE_DOMAINS
    )


def _filter_youtube_cookies(jar: Any) -> YoutubeDLCookieJar:
    """
    Filter a cookie jar strictly to YouTube/Google authentication domains
    so unrelated banking/email/session cookies are NEVER written to disk.
    """
    filtered = YoutubeDLCookieJar()
    if jar is None:
        return filtered
    for cookie in jar:
        domain = getattr(cookie, "domain", "")
        if _is_allowed_cookie_domain(domain) and isinstance(
            cookie, http.cookiejar.Cookie
        ):
            filtered.set_cookie(cookie)
    return filtered


def _get_saved_cookie_browser() -> str:
    """Return the browser name recorded in youtube_cookies.meta.json, or ''."""
    if not SAVED_COOKIES_META_FILE.is_file():
        return ""
    try:
        with open(SAVED_COOKIES_META_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("browser"), str):
            return data["browser"].strip().lower()
    except (json.JSONDecodeError, OSError):
        pass
    return ""


def _save_cookie_jar_atomic(
    jar: YoutubeDLCookieJar,
    target_path: Path = SAVED_COOKIES_FILE,
    browser_name: str = "",
) -> int:
    """Atomically write *jar* to *target_path* with 0o600 permissions on POSIX."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_cookie: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target_path.parent,
            prefix=".youtube_cookies_",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_cookie = Path(tmp_fh.name)
        jar.save(str(tmp_cookie), ignore_discard=True, ignore_expires=True)
        if os.name == "posix":
            os.chmod(tmp_cookie, 0o600)
        os.replace(tmp_cookie, target_path)
    except Exception:
        if tmp_cookie is not None:
            try:
                tmp_cookie.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    if browser_name and target_path == SAVED_COOKIES_FILE:
        tmp_meta: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=SAVED_COOKIES_META_FILE.parent,
                prefix=".youtube_cookies_meta_",
                suffix=".tmp",
                delete=False,
            ) as meta_fh:
                tmp_meta = Path(meta_fh.name)
                json.dump({"browser": browser_name.strip().lower()}, meta_fh)
            if os.name == "posix":
                os.chmod(tmp_meta, 0o600)
            os.replace(tmp_meta, SAVED_COOKIES_META_FILE)
        except OSError as exc:
            logger.warning("Could not write cookie metadata file: %s", exc)
            if tmp_meta is not None:
                try:
                    tmp_meta.unlink(missing_ok=True)
                except OSError:
                    pass

    return get_saved_cookie_count(target_path)


def clear_saved_cookies() -> bool:
    """Remove cached YouTube cookies and browser metadata from CONFIG_DIR."""
    removed = False
    for path in (SAVED_COOKIES_FILE, SAVED_COOKIES_META_FILE):
        try:
            if path.exists():
                path.unlink(missing_ok=True)
                removed = True
        except OSError as exc:
            logger.warning("Could not remove %s: %s", path, exc)
    return removed


def get_saved_cookie_count(filepath: Path | None = None) -> int:
    """Count non-comment cookie lines in a Netscape cookies.txt file."""
    path = filepath or SAVED_COOKIES_FILE
    if not path.is_file():
        return 0
    try:
        count = 0
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    count += 1
        return count
    except OSError:
        return 0


def sync_browser_cookies(browser_name: str) -> tuple[bool, str, int]:
    """
    Extract YouTube/Google cookies from *browser_name* and save them atomically
    to SAVED_COOKIES_FILE. Returns (success, message, cookie_count).
    """
    b_name = (browser_name or "").strip().lower()
    if b_name in ("", "none", "file"):
        return False, "No browser selected.", 0

    try:
        from yt_dlp.cookies import extract_cookies_from_browser

        raw_jar = extract_cookies_from_browser(b_name)
        filtered_jar = _filter_youtube_cookies(raw_jar)
        if len(filtered_jar) > 0:
            count = _save_cookie_jar_atomic(
                filtered_jar, SAVED_COOKIES_FILE, browser_name=b_name
            )
            return (
                True,
                f"Successfully saved {count} YouTube/Google cookies from {b_name.capitalize()}.",
                count,
            )
        return False, f"No YouTube/Google cookies found in {b_name.capitalize()}.", 0
    except Exception as exc:
        err = _clean_ansi(str(exc))
        existing_browser = _get_saved_cookie_browser()
        existing = (
            get_saved_cookie_count(SAVED_COOKIES_FILE)
            if (not existing_browser or existing_browser == b_name)
            else 0
        )
        if any(
            marker in err
            for marker in ("Could not copy", "Permission denied", "DPAPI", "Failed to decrypt")
        ):
            if existing > 0:
                msg = (
                    f"{b_name.capitalize()} is open or locked. "
                    f"Keeping {existing} existing cookies active!"
                )
                return True, msg, existing
            msg = (
                f"{b_name.capitalize()} cookies are locked by Windows/browser (DPAPI). "
                "Use 'none' or import a cookies.txt file."
            )
        else:
            msg = f"Could not extract cookies from {b_name.capitalize()}: {err[:80]}"
        return False, msg, existing


def resolve_cookie_opts(cookie_source: str = "none", cookie_file: str = "") -> dict:
    """
    Resolve yt-dlp cookie options while avoiding live browser DB lock failures
    and preventing stale cross-browser cookie reuse.
    """
    source = (cookie_source or "none").strip().lower()

    if source == "file" and cookie_file and Path(cookie_file).is_file():
        return {"cookiefile": str(cookie_file)}

    if source in _SUPPORTED_COOKIE_BROWSERS:
        saved_browser = _get_saved_cookie_browser()
        matches_source = not saved_browser or saved_browser == source
        if (
            matches_source
            and SAVED_COOKIES_FILE.is_file()
            and SAVED_COOKIES_FILE.stat().st_size > 0
        ):
            return {"cookiefile": str(SAVED_COOKIES_FILE)}

        # Either no cached file exists or the user switched browser source
        ok, _, _ = sync_browser_cookies(source)
        if ok and SAVED_COOKIES_FILE.is_file() and SAVED_COOKIES_FILE.stat().st_size > 0:
            return {"cookiefile": str(SAVED_COOKIES_FILE)}

        # Never fall back to live 'cookiesfrombrowser' (triggers fatal DPAPI errors)
        return {}

    return {}


# ══════════════════════════════════════════════════════════════════
# Downloader class
# ══════════════════════════════════════════════════════════════════

class Downloader:
    """Downloads Spotify tracks via yt-dlp + mutagen with smart matching & progress."""

    def __init__(
        self,
        music_dir: str,
        output_format: str = "mp3",
        bitrate: str = "320k",
        cookie_source: str = "none",
        cookie_file: str = "",
        concurrent_workers: int = 2,
        export_m3u8: bool = True,
        filename_template: str = DEFAULT_FILENAME_TEMPLATE,
        create_subfolder: bool = True,
        skip_existing: bool = True,
        embed_lyrics: bool = True,
        save_lrc: bool = False,
        normalize_audio: bool = False,
        speed_limit: str = "unlimited",
        upgrade_existing: bool = False,
        replace_old_format: bool = True,
    ):
        self.music_dir = music_dir or ""
        self.output_format = (output_format or "mp3").strip().lower()
        self.bitrate = bitrate or "320k"
        self.cookie_source = (cookie_source or "none").strip().lower()
        self.cookie_file = cookie_file or ""
        self.concurrent_workers = max(1, min(_safe_int(concurrent_workers, 2), 4))
        self.export_m3u8 = bool(export_m3u8)
        self.filename_template = (
            filename_template.strip()
            if isinstance(filename_template, str) and filename_template.strip()
            else DEFAULT_FILENAME_TEMPLATE
        )
        self.create_subfolder = bool(create_subfolder)
        self.skip_existing = bool(skip_existing)
        self.embed_lyrics = bool(embed_lyrics)
        self.save_lrc = bool(save_lrc)
        self.normalize_audio = bool(normalize_audio)
        self.speed_limit = (
            speed_limit.strip()
            if isinstance(speed_limit, str) and speed_limit.strip()
            else "unlimited"
        )
        self.upgrade_existing = bool(upgrade_existing)
        self.replace_old_format = bool(replace_old_format)

        self._cancel_event = threading.Event()
        self._ffmpeg_path = find_ffmpeg()
        self._js_runtimes = _find_js_runtime()
        self._http_session = requests.Session()
        self._art_cache: OrderedDict[str, bytes] = OrderedDict()
        self._art_inflight: dict[str, threading.Event] = {}
        self._art_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._progress_lock = threading.Lock()
        self._cookie_lock = threading.Lock()
        self._cookie_opts = resolve_cookie_opts(self.cookie_source, self.cookie_file)
        self.failed_tracks: list[dict] = []
        self.last_output_dir: Path | None = None
        self.last_skipped_count: int = 0
        self.last_upgraded_count: int = 0

    def cancel(self) -> None:
        """Request cancellation of the active download batch."""
        self._cancel_event.set()

    @property
    def is_cancelled(self) -> bool:
        """Return True if cancellation has been requested."""
        return self._cancel_event.is_set()

    def _get_cookie_opts(self) -> dict:
        with self._cookie_lock:
            return dict(self._cookie_opts)

    def _disable_cookies(self) -> None:
        with self._cookie_lock:
            self._cookie_opts = {}

    def _build_base_ydl_opts(
        self,
        output_dir: Path,
        safe_name: str,
        progress_hook: Callable[[dict], None],
    ) -> dict:
        """Build base yt-dlp options with safe paths and format/codec mapping."""
        safe_outtmpl = safe_name.replace("%", "%%")
        preferred_codec = _YTDLP_CODEC_MAP.get(self.output_format, self.output_format)
        bitrate_num = _extract_bitrate_number(self.bitrate, default="320")

        postprocessor: dict[str, Any] = {
            "key": "FFmpegExtractAudio",
            "preferredcodec": preferred_codec,
        }
        if self.output_format not in LOSSLESS_FORMATS:
            postprocessor["preferredquality"] = bitrate_num

        ydl_opts: dict[str, Any] = {
            "format": "bestaudio/best",
            "playlist_items": "1",
            "postprocessors": [postprocessor],
            "paths": {"home": str(output_dir)},
            "outtmpl": {"default": f"{safe_outtmpl}.%(ext)s"},
            "quiet": True,
            "no_warnings": True,
            "no_color": True,
            "progress_hooks": [progress_hook],
            "noplaylist": False,
            "retries": 5,
            "fragment_retries": 5,
            "file_access_retries": 3,
            "socket_timeout": 30,
        }

        if self.normalize_audio:
            ydl_opts["postprocessor_args"] = {
                "extractaudio": ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
            }

        rate_bytes = _parse_speed_limit_bytes(self.speed_limit)
        if rate_bytes is not None and rate_bytes > 0:
            ydl_opts["ratelimit"] = rate_bytes

        if self._ffmpeg_path:
            ydl_opts["ffmpeg_location"] = str(Path(self._ffmpeg_path).parent)

        if self._js_runtimes:
            ydl_opts["js_runtimes"] = self._js_runtimes
            ydl_opts["remote_components"] = {"ejs:github"}

        cookie_opts = self._get_cookie_opts()
        if cookie_opts:
            ydl_opts.update(cookie_opts)

        return ydl_opts

    def _pick_best_candidate_url(
        self,
        query: str,
        track: dict,
        ydl_opts: dict,
        has_more_queries: bool,
    ) -> str | None:
        """
        For ytsearch5: queries, run flat metadata extraction and score candidates
        with _score_youtube_candidate(). Returns the best video URL, or None to
        fall back / try the next query.
        """
        if not query.startswith("ytsearch5:"):
            return None

        probe_opts = {
            k: v
            for k, v in ydl_opts.items()
            if k
            not in (
                "postprocessors",
                "postprocessor_args",
                "progress_hooks",
                "outtmpl",
                "paths",
                "format",
            )
        }
        probe_opts["extract_flat"] = "in_playlist"
        probe_opts["playlist_items"] = "1-5"

        with yt_dlp.YoutubeDL(probe_opts) as probe_ydl:
            info = probe_ydl.extract_info(query, download=False)

        if not isinstance(info, dict):
            return None
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        if not entries:
            return None

        scored = sorted(
            ((_score_youtube_candidate(e, track), e) for e in entries),
            key=lambda pair: pair[0],
            reverse=True,
        )
        best_score, best_entry = scored[0]
        if best_score <= -500.0 and has_more_queries:
            return None

        video_url = best_entry.get("webpage_url") or best_entry.get("url")
        if video_url and str(video_url).startswith(("http://", "https://")):
            return str(video_url)
        vid_id = best_entry.get("id")
        if vid_id:
            return f"https://www.youtube.com/watch?v={vid_id}"
        return None

    @staticmethod
    def _find_existing_audio_for_stem(
        output_dir: Path, safe_name: str, target_format: str
    ) -> Path | None:
        """
        Find an existing audio file for *safe_name* in *output_dir*.
        Checks the exact *target_format* first, then scans the other
        AUDIO_EXTENSIONS (preferring lossless formats, then largest file size).
        """
        target_ext = (target_format or "mp3").strip().lower().lstrip(".") or "mp3"
        exact_path = output_dir / f"{safe_name}.{target_ext}"
        try:
            if exact_path.is_file():
                return exact_path
        except OSError:
            pass

        other_matches: list[Path] = []
        for ext in AUDIO_EXTENSIONS:
            clean_ext = ext.lstrip(".")
            if clean_ext == target_ext:
                continue
            candidate = output_dir / f"{safe_name}.{clean_ext}"
            try:
                if candidate.is_file():
                    other_matches.append(candidate)
            except OSError:
                continue

        if not other_matches:
            return None

        def _rank(p: Path) -> tuple[int, int]:
            fmt = p.suffix.lstrip(".").lower()
            is_lossless = 1 if fmt in LOSSLESS_FORMATS else 0
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            return (is_lossless, size)

        return max(other_matches, key=_rank)

    def _cleanup_leftovers(
        self,
        output_dir: Path,
        safe_name: str,
        keep_final: bool,
        final_path: Path,
        preserve_paths: set[Path] | None = None,
    ) -> None:
        """Clean up temporary (.part/.ytdl/.temp) or failed intermediate files safely."""
        pattern = f"{glob.escape(safe_name)}.*"
        resolved_preserve: set[Path] = set()
        if preserve_paths:
            for p in preserve_paths:
                try:
                    resolved_preserve.add(p.resolve())
                except OSError:
                    resolved_preserve.add(p)

        try:
            for candidate in output_dir.glob(pattern):
                if keep_final and candidate == final_path:
                    continue
                if preserve_paths:
                    try:
                        cand_resolved = candidate.resolve()
                    except OSError:
                        cand_resolved = candidate
                    if cand_resolved in resolved_preserve or candidate in preserve_paths:
                        continue
                if not keep_final or candidate.suffix.lower() in _TEMP_SUFFIXES:
                    try:
                        candidate.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError:
            pass

    def _handle_lyrics(
        self,
        track: dict,
        final_path: Path,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        """
        Fetch lyrics for *track* when embed_lyrics or save_lrc is enabled,
        optionally save a sidecar .lrc file, and return plain/synced text for
        embedding in audio metadata. Never raises or fails a track.
        """
        if not (self.embed_lyrics or self.save_lrc) or not final_path.is_file():
            return ""
        try:
            result = lyrics.fetch_lyrics(
                track, session=self._http_session, timeout=4.0
            )
            if not result or not result.has_lyrics:
                return ""
            if self.save_lrc:
                try:
                    lyrics.write_lrc_file(final_path, result)
                except Exception as lrc_exc:
                    logger.debug("Failed to save .lrc for %s: %s", final_path, lrc_exc)
            if self.embed_lyrics:
                return result.plain.strip() or result.synced.strip()
        except Exception as exc:
            logger.debug("Lyrics handling failed for %s: %s", final_path, exc)
        return ""

    # ------------------------------------------------------------------
    # Single track download
    # ------------------------------------------------------------------

    def _download_single(
        self,
        track: dict,
        output_dir: Path,
        safe_name: str | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        """
        Download and tag a single track, with optional atomic quality/format upgrade.
        Returns one of: 'done', 'upgraded', 'skipped', 'failed', 'cancelled'.
        """
        if self._cancel_event.is_set():
            return "cancelled"

        artists = str(track.get("artists") or "Unknown")
        title = str(track.get("name") or "Unknown")
        resolved_name = safe_name or render_filename_template(track, self.filename_template)
        final_path = output_dir / f"{resolved_name}.{self.output_format}"

        is_upgrading = False
        upgrade_existing_path: Path | None = None
        upgrade_backup_path: Path | None = None
        upgrade_same_format = False
        preserve_paths: set[Path] = set()

        if self.upgrade_existing:
            existing_path = self._find_existing_audio_for_stem(
                output_dir, resolved_name, self.output_format
            )
            if existing_path is not None:
                info = inspect_audio_file(existing_path)
                upgradeable, reason = is_track_upgradeable(
                    info, self.output_format, self.bitrate
                )
                if not upgradeable:
                    if self.skip_existing:
                        if on_log:
                            on_log(f"⏭ Already up to date ({existing_path.name})")
                        return "skipped"
                else:
                    is_upgrading = True
                    upgrade_existing_path = existing_path
                    if on_log:
                        on_log(f"⬆️ Upgrading {resolved_name} ({reason})...")
                    try:
                        same_file = existing_path.resolve() == final_path.resolve()
                    except OSError:
                        same_file = existing_path == final_path

                    # Preserve any existing sidecar .lrc file sharing the same stem
                    existing_lrc = output_dir / f"{resolved_name}.lrc"
                    try:
                        if existing_lrc.is_file():
                            preserve_paths.add(existing_lrc)
                    except OSError:
                        pass

                    if same_file:
                        upgrade_same_format = True
                        upgrade_backup_path = (
                            output_dir
                            / f".{resolved_name}.spodo_upgrade_bak.{self.output_format}"
                        )
                        try:
                            os.replace(existing_path, upgrade_backup_path)
                        except OSError as exc:
                            logger.warning(
                                "Could not create atomic upgrade backup for %s: %s",
                                existing_path,
                                exc,
                            )
                            if on_log:
                                on_log(f"   ❌ Error: could not back up {existing_path.name}: {exc}")
                            return "failed"
                        preserve_paths.add(upgrade_backup_path)
                    else:
                        # Cross-format upgrade: keep existing_path untouched during download
                        preserve_paths.add(existing_path)
        elif self.skip_existing:
            # Skip only if skip_existing is enabled and existing file is non-trivial (> 1 KB)
            try:
                if final_path.is_file() and final_path.stat().st_size > _MIN_VALID_AUDIO_BYTES:
                    if on_log:
                        on_log(t("already_exists_log"))
                    return "skipped"
            except OSError:
                pass

        progress_state = {"last_pct": ""}

        def _progress_hook(d: dict) -> None:
            if self._cancel_event.is_set():
                raise DownloadCancelled("Cancelled by user")
            if d.get("status") == "downloading" and on_log:
                raw_pct = d.get("_percent_str", "")
                pct = _clean_ansi(raw_pct).strip()
                if pct and pct != progress_state["last_pct"]:
                    speed = _clean_ansi(d.get("_speed_str", "")).strip()
                    on_log(f"   ⬇ {pct}  {speed}")
                    progress_state["last_pct"] = pct
            elif d.get("status") == "finished" and on_log:
                on_log(t("converting_log", format=self.output_format))

        def _final_file_is_valid() -> bool:
            try:
                return (
                    final_path.is_file()
                    and final_path.stat().st_size > _MIN_VALID_AUDIO_BYTES
                )
            except OSError:
                return False

        ydl_opts = self._build_base_ydl_opts(output_dir, resolved_name, _progress_hook)
        candidate_queries = _generate_candidate_queries(
            artists, title, isrc=str(track.get("isrc") or "")
        )

        downloaded = False
        cancelled = False
        last_error: Exception | None = None
        cookie_warned = False
        min_required_size = _MIN_VALID_AUDIO_BYTES if is_upgrading else 0
        upgrade_valid = False

        try:
            for q_idx, query in enumerate(candidate_queries):
                if self._cancel_event.is_set():
                    cancelled = True
                    break

                # Refresh cookie opts in case another worker disabled broken cookies
                if not self._get_cookie_opts() and (
                    "cookiefile" in ydl_opts or "cookiesfrombrowser" in ydl_opts
                ):
                    ydl_opts = {
                        k: v
                        for k, v in ydl_opts.items()
                        if k not in ("cookiefile", "cookiesfrombrowser")
                    }

                has_more = q_idx < len(candidate_queries) - 1
                target_query = query

                if query.startswith("ytsearch5:"):
                    try:
                        picked = self._pick_best_candidate_url(
                            query, track, ydl_opts, has_more
                        )
                        if picked:
                            target_query = picked
                    except DownloadCancelled:
                        cancelled = True
                        break
                    except Exception as probe_exc:
                        logger.debug(
                            "Smart candidate probe failed for %r (%s); falling back to direct search.",
                            query,
                            probe_exc,
                        )

                if self._cancel_event.is_set():
                    cancelled = True
                    break

                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        ydl.download([target_query])

                    if final_path.is_file() and final_path.stat().st_size > min_required_size:
                        downloaded = True
                        break
                except DownloadCancelled:
                    cancelled = True
                    break
                except Exception as exc:
                    last_error = exc
                    err_text = str(exc)

                    # Cookie / DPAPI lock failure: disable cookies globally and retry directly
                    if any(
                        m in err_text
                        for m in ("DPAPI", "Failed to decrypt", "Could not copy")
                    ) and (
                        "cookiefile" in ydl_opts or "cookiesfrombrowser" in ydl_opts
                    ):
                        if not cookie_warned and on_log:
                            on_log(
                                "   ⚠️ Browser cookies failed (DPAPI/locked). "
                                "Falling back to direct download..."
                            )
                            cookie_warned = True
                        self._disable_cookies()
                        ydl_opts = {
                            k: v
                            for k, v in ydl_opts.items()
                            if k not in ("cookiefile", "cookiesfrombrowser")
                        }
                        try:
                            with yt_dlp.YoutubeDL(ydl_opts) as clean_ydl:
                                clean_ydl.download([target_query])
                            if (
                                final_path.is_file()
                                and final_path.stat().st_size > min_required_size
                            ):
                                downloaded = True
                                break
                        except DownloadCancelled:
                            cancelled = True
                            break
                        except Exception as retry_exc:
                            last_error = retry_exc
                            if _is_bot_or_rate_limit_error(str(retry_exc)):
                                self._cancel_event.wait(random.uniform(1.5, 3.5))
                                break
                            continue

                    if (
                        not cookie_warned
                        and on_log
                        and ("Could not copy" in err_text or "Permission denied" in err_text)
                        and "cookie" in err_text.lower()
                    ):
                        on_log(
                            f"   ⚠️ {self.cookie_source.capitalize()} is currently open "
                            "and locking cookies."
                        )
                        on_log(
                            "      Close your browser briefly or import a cookies.txt file in Settings."
                        )
                        cookie_warned = True

                    # Short-circuit remaining queries on YouTube bot-block or 429
                    if _is_bot_or_rate_limit_error(err_text):
                        logger.warning("YouTube bot/rate-limit detected: %s", _clean_ansi(err_text))
                        self._cancel_event.wait(random.uniform(1.5, 3.5))
                        break

                    continue
        finally:
            keep_final = downloaded and not cancelled and not self._cancel_event.is_set()
            if is_upgrading:
                upgrade_valid = keep_final and _final_file_is_valid()
                keep_final = upgrade_valid

            self._cleanup_leftovers(
                output_dir,
                resolved_name,
                keep_final=keep_final,
                final_path=final_path,
                preserve_paths=preserve_paths if preserve_paths else None,
            )

            if upgrade_same_format and upgrade_backup_path is not None:
                if upgrade_valid:
                    try:
                        upgrade_backup_path.unlink(missing_ok=True)
                    except OSError as exc:
                        logger.warning(
                            "Could not remove upgrade backup %s: %s",
                            upgrade_backup_path,
                            exc,
                        )
                elif upgrade_backup_path.is_file():
                    try:
                        os.replace(upgrade_backup_path, final_path)
                    except OSError as exc:
                        logger.warning(
                            "Could not restore upgrade backup %s to %s: %s",
                            upgrade_backup_path,
                            final_path,
                            exc,
                        )

        if cancelled or self._cancel_event.is_set():
            return "cancelled"

        if not downloaded or not final_path.is_file() or (is_upgrading and not upgrade_valid):
            if on_log:
                if last_error:
                    clean_err = _clean_ansi(str(last_error)).strip()
                    on_log(f"   ❌ Error: {clean_err}")
                else:
                    on_log("   ⚠️ Track not found on YouTube / YouTube Music")
            return "failed"

        # Fetch optional lyrics & write .lrc sidecar before tagging
        lyrics_text = self._handle_lyrics(track, final_path, on_log)

        # Tag with Spotify metadata + album art + optional lyrics
        art_url = track.get("album_art") or track.get("cover_url") or ""
        art_data = _fetch_album_art(
            art_url,
            self._art_cache,
            lock=self._art_lock,
            session=self._http_session,
            inflight=self._art_inflight,
        )
        _tag_file(
            final_path,
            track,
            self.output_format,
            art_data,
            lyrics_text=lyrics_text,
        )

        if is_upgrading:
            if (
                not upgrade_same_format
                and upgrade_existing_path is not None
                and self.replace_old_format
                and _final_file_is_valid()
            ):
                try:
                    upgrade_existing_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(
                        "Could not remove old format file %s after upgrade: %s",
                        upgrade_existing_path,
                        exc,
                    )
            return "upgraded"

        return "done"

    # ------------------------------------------------------------------
    # Batch download
    # ------------------------------------------------------------------

    @staticmethod
    def _prepare_work_items(
        tracks: list[dict],
        filename_template: str = DEFAULT_FILENAME_TEMPLATE,
    ) -> list[tuple[int, dict, str]]:
        """
        Deduplicate tracks by Spotify ID (keeping first occurrence) and
        pre-allocate unique case-insensitive filenames so parallel threads
        never collide on the same output file.
        """
        seen_ids: set[str] = set()
        used_names: dict[str, int] = {}
        work_items: list[tuple[int, dict, str]] = []

        for orig_idx, trk in enumerate(tracks):
            if not isinstance(trk, dict):
                continue
            tid = str(trk.get("id") or "").strip()
            if tid:
                if tid in seen_ids:
                    continue
                seen_ids.add(tid)

            base = render_filename_template(trk, filename_template)
            key = base.lower()

            if key not in used_names:
                used_names[key] = 1
                unique_name = base
            else:
                while True:
                    used_names[key] += 1
                    suffix = f" ({used_names[key]})"
                    max_base = max(1, _MAX_FILENAME_LEN - len(suffix))
                    candidate = _sanitize_filename(
                        f"{base[:max_base].rstrip('. ')}{suffix}"
                    )
                    if candidate.lower() not in used_names:
                        used_names[candidate.lower()] = 1
                        unique_name = candidate
                        break

            work_items.append((orig_idx, trk, unique_name))

        return work_items

    def download_tracks(
        self,
        tracks: list[dict],
        folder_name: str = "",
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int, int], None] | None = None,
        on_complete: Callable[[int, int, int], None] | None = None,
        on_track_status: Callable[[int, str, str], None] | None = None,
        *,
        collection_name: str | None = None,
    ) -> None:
        """
        Download a list of tracks with parallel safety, per-track status callbacks,
        and optional M3U8 playlist export.
        """
        self._cancel_event.clear()
        self.failed_tracks = []
        self.last_skipped_count = 0
        self.last_upgraded_count = 0

        def log_safe(msg: str) -> None:
            if on_log:
                with self._log_lock:
                    on_log(msg)

        def emit_status(idx: int, status: str, detail: str = "") -> None:
            if on_track_status:
                try:
                    on_track_status(idx, status, detail)
                except Exception as exc:
                    logger.debug("on_track_status callback error: %s", exc)

        # Validate download directory
        if not isinstance(self.music_dir, str) or not self.music_dir.strip():
            log_safe("❌ No download folder configured. Please select a music directory first.")
            total_in = len(tracks)
            if on_complete:
                on_complete(0, total_in, total_in)
            return

        # Ensure FFmpeg is available before launching workers
        if not self._ffmpeg_path:
            self._ffmpeg_path = find_ffmpeg()
        if not self._ffmpeg_path:
            self._ffmpeg_path = ensure_ffmpeg(log_safe)
        if not self._ffmpeg_path:
            log_safe(
                "❌ FFmpeg is required to convert audio but could not be found or installed. "
                "Aborting download."
            )
            total_in = len(tracks)
            if on_complete:
                on_complete(0, total_in, total_in)
            return

        effective_folder = (
            folder_name
            if folder_name
            else (collection_name if collection_name is not None else "")
        )

        output_dir = _resolve_output_dir(
            self.music_dir, effective_folder, self.create_subfolder
        )

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log_safe(f"❌ Could not create output folder {output_dir}: {exc}")
            total_in = len(tracks)
            if on_complete:
                on_complete(0, total_in, total_in)
            return

        self.last_output_dir = output_dir

        with self._cookie_lock:
            self._cookie_opts = resolve_cookie_opts(self.cookie_source, self.cookie_file)
            cookie_file_active = self._cookie_opts.get("cookiefile")

        if cookie_file_active and on_log:
            c_path = Path(cookie_file_active)
            count = get_saved_cookie_count(c_path)
            if count > 0:
                log_safe(f"🍪 YouTube cookies active: {count} cookies ({c_path.name})")
            else:
                log_safe(f"🍪 YouTube cookie file active: {c_path.name}")

        work_items = self._prepare_work_items(tracks, self.filename_template)
        total = len(work_items)
        completed = 0
        failed = 0
        m3u8_records: list[tuple[int, dict, str]] = []

        if total == 0:
            if on_complete:
                on_complete(0, 0, 0)
            return

        workers = self.concurrent_workers
        if workers > 1 and total > 1:
            log_safe(f"⚡ Parallel downloads active: {workers} concurrent threads")

        def _worker_task(
            display_pos: int, orig_idx: int, trk: dict, unique_name: str
        ) -> tuple[str, str]:
            if self._cancel_event.is_set():
                emit_status(orig_idx, "cancelled", "")
                return "cancelled", ""

            display = f"{trk.get('artists', '?')} - {trk.get('name', '?')}"
            emit_status(orig_idx, "downloading", display)
            log_safe(f"▶ [{display_pos}/{total}] {display}")

            status = self._download_single(
                trk, output_dir, safe_name=unique_name, on_log=log_safe
            )
            filename = f"{unique_name}.{self.output_format}"

            if status == "done":
                log_safe(f"✅ Completed [{display_pos}/{total}]: {display}")
                emit_status(orig_idx, "done", filename)
            elif status == "upgraded":
                log_safe(f"⬆️ Upgraded [{display_pos}/{total}]: {display}")
                emit_status(orig_idx, "upgraded", filename)
            elif status == "skipped":
                emit_status(orig_idx, "skipped", filename)
            elif status == "cancelled":
                emit_status(orig_idx, "cancelled", "")
            else:
                log_safe(f"⚠️ Failed [{display_pos}/{total}]: {display}")
                emit_status(orig_idx, "failed", display)
            return status, filename

        if workers <= 1 or total <= 1:
            for pos, (orig_idx, trk, unique_name) in enumerate(work_items, start=1):
                if self._cancel_event.is_set():
                    log_safe(t("download_cancelled_log"))
                    emit_status(orig_idx, "cancelled", "")
                    break

                status, filename = _worker_task(pos, orig_idx, trk, unique_name)
                if status == "cancelled":
                    log_safe(t("download_cancelled_log"))
                    break
                if status in ("done", "upgraded", "skipped"):
                    completed += 1
                    if status == "skipped":
                        self.last_skipped_count += 1
                    elif status == "upgraded":
                        self.last_upgraded_count += 1
                    m3u8_records.append((orig_idx, trk, filename))
                else:
                    failed += 1
                    self.failed_tracks.append(trk)

                if on_progress:
                    on_progress(completed, failed, total)
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_map = {
                    executor.submit(
                        _worker_task, pos, orig_idx, trk, unique_name
                    ): (orig_idx, trk)
                    for pos, (orig_idx, trk, unique_name) in enumerate(
                        work_items, start=1
                    )
                }

                for future in as_completed(future_map):
                    orig_idx, trk_ref = future_map[future]
                    try:
                        status, filename = future.result()
                    except DownloadCancelled:
                        status, filename = "cancelled", ""
                    except Exception as exc:
                        logger.warning("Worker raised unexpected exception: %s", exc)
                        status, filename = "failed", ""

                    with self._progress_lock:
                        if status in ("done", "upgraded", "skipped"):
                            completed += 1
                            if status == "skipped":
                                self.last_skipped_count += 1
                            elif status == "upgraded":
                                self.last_upgraded_count += 1
                            m3u8_records.append((orig_idx, trk_ref, filename))
                        elif status == "failed":
                            failed += 1
                            self.failed_tracks.append(trk_ref)
                        # Cancelled tracks are intentionally NOT counted as failed
                        current_c = completed
                        current_f = failed

                    if on_progress:
                        on_progress(current_c, current_f, total)

                    if self._cancel_event.is_set():
                        for f in future_map:
                            f.cancel()

        # Export M3U8 playlist for collection downloads when enabled
        if self.export_m3u8 and effective_folder.strip() and m3u8_records:
            m3u8_records.sort(key=lambda rec: rec[0])
            ordered_entries = [(trk, fname) for _, trk, fname in m3u8_records]
            m3u8_path = write_m3u8_playlist(output_dir, effective_folder, ordered_entries)
            if m3u8_path:
                log_safe(f"📝 Playlist exported: {m3u8_path.name}")

        # Final summary
        log_safe("─" * 50)
        if self._cancel_event.is_set():
            log_safe(
                t("download_stopped_log", completed=completed, failed=failed, total=total)
            )
        else:
            log_safe(
                t("download_complete_log", completed=completed, failed=failed, total=total)
            )
        log_safe(t("saved_in_log", path=str(output_dir)))

        if on_complete:
            on_complete(completed, failed, total)


# ══════════════════════════════════════════════════════════════════
# Connection Test
# ══════════════════════════════════════════════════════════════════

def test_youtube_auth(
    cookie_source: str = "none", cookie_file: str = ""
) -> tuple[bool, str]:
    """Test whether YouTube access works with the configured cookie settings."""
    source = (cookie_source or "none").strip().lower()

    if source == "file":
        if not cookie_file or not Path(cookie_file).is_file():
            return False, "Selected cookies.txt file does not exist."
    elif source in _SUPPORTED_COOKIE_BROWSERS:
        saved_browser = _get_saved_cookie_browser()
        matches_source = not saved_browser or saved_browser == source
        if not (
            matches_source
            and SAVED_COOKIES_FILE.is_file()
            and SAVED_COOKIES_FILE.stat().st_size > 0
        ):
            ok_sync, sync_msg, _ = sync_browser_cookies(source)
            if not ok_sync:
                return False, sync_msg

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 15,
        "extract_flat": "in_playlist",
    }
    js_runtimes = _find_js_runtime()
    if js_runtimes:
        ydl_opts["js_runtimes"] = js_runtimes
        ydl_opts["remote_components"] = {"ejs:github"}

    cookie_opts = resolve_cookie_opts(source, cookie_file)
    ydl_opts.update(cookie_opts)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info("ytsearch1:music", download=False)
            entries = (info.get("entries") or []) if isinstance(info, dict) else []
            has_result = bool(
                (isinstance(info, dict) and info.get("title") and not entries)
                or (entries and isinstance(entries[0], dict) and entries[0].get("title"))
            )
            if has_result:
                cookie_desc = ""
                if "cookiefile" in cookie_opts:
                    c_count = get_saved_cookie_count(Path(cookie_opts["cookiefile"]))
                    cookie_desc = (
                        f" ({c_count} cookies active)" if c_count else " (file active)"
                    )
                elif "cookiesfrombrowser" in cookie_opts:
                    cookie_desc = f" ({source.capitalize()} active)"
                return True, f"Connection succeeded!{cookie_desc}"
            return False, "No metadata received."
    except Exception as exc:
        err = _clean_ansi(str(exc))
        if "Could not copy" in err or "Permission denied" in err:
            return (
                False,
                f"{source.capitalize()} is currently open. "
                "Close your browser or use a cookies.txt file.",
            )
        if "DPAPI" in err or "Failed to decrypt" in err:
            return (
                False,
                f"{source.capitalize()} cookies are locked by browser (DPAPI). "
                "Use 'none' or import cookies.txt.",
            )
        if _is_bot_or_rate_limit_error(err):
            return (
                False,
                "YouTube requires authentication. Use cookies.txt or sign in via browser.",
            )
        return False, err[:120]
