"""
Spodo - Configuration management.
Stores app settings in ~/.spodo/config.json (or %APPDATA%/spodo/config.json),
configures rotating file logging, and detects the default music directory.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

DEFAULT_REDIRECT_URI = "http://127.0.0.1:3001/api/callback"
SUPPORTED_BROWSERS = ("brave", "chrome", "edge", "firefox", "opera", "vivaldi")
SUPPORTED_FORMATS = ("mp3", "flac", "ogg", "opus", "m4a", "wav")
SUPPORTED_BITRATES = ("128k", "192k", "256k", "320k")
SPEED_LIMIT_OPTIONS = ("unlimited", "1M", "2M", "5M", "10M")
LOSSLESS_FORMATS = ("flac", "wav")
DEFAULT_FILENAME_TEMPLATE = "{artists} - {title}"
FILENAME_TEMPLATES = (
    "{artists} - {title}",
    "{track_number:02d} - {title}",
    "{track_number:02d} - {artists} - {title}",
    "{title} - {artists}",
    "{album} - {track_number:02d} - {title}",
)
MAX_RECENT_URLS = 10
MAX_HISTORY_ENTRIES = 100

_PLACEHOLDER_CREDENTIALS = frozenset({
    "your_client_id_here",
    "jouw_client_id_hier",
    "your_client_secret_here",
    "jouw_client_secret_hier",
    "your-client-id",
    "your-client-secret",
    "changeme",
    "placeholder",
})

_CONFIG_LOCK = threading.Lock()
_HISTORY_LOCK = threading.Lock()
_LOGGING_LOCK = threading.Lock()
_logger = logging.getLogger("spodo.config")


def _dir_is_writable(directory: Path) -> bool:
    """Return True if *directory* can be created and written to."""
    test_file = directory / f".write_test_{os.getpid()}_{threading.get_ident()}"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        test_file.write_text("", encoding="utf-8")
        test_file.unlink(missing_ok=True)
        return True
    except (PermissionError, OSError):
        try:
            test_file.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _determine_config_dir() -> Path:
    """
    Determine a reliable, writable configuration directory for Spodo.
    1. Try ~/.spodo.
    2. On Windows (or if APPDATA/LOCALAPPDATA is set): try %APPDATA%/spodo.
    3. Try local project directory fallback (.spodo), verifying writability.
    4. Last resort: return ~/.spodo.
    """
    home_candidate = Path.home() / ".spodo"
    if _dir_is_writable(home_candidate):
        return home_candidate

    appdata = os.getenv("APPDATA") or os.getenv("LOCALAPPDATA")
    if appdata:
        appdata_candidate = Path(appdata) / "spodo"
        if _dir_is_writable(appdata_candidate):
            return appdata_candidate

    local_dir = Path(__file__).resolve().parent / ".spodo"
    if _dir_is_writable(local_dir):
        return local_dir

    return home_candidate


CONFIG_DIR = _determine_config_dir()
CONFIG_FILE = CONFIG_DIR / "config.json"
HISTORY_FILE = CONFIG_DIR / "history.json"
SPOTIFY_CACHE_PATH = str(CONFIG_DIR / ".spotify_cache")
PUBLIC_CACHE_PATH = str(CONFIG_DIR / ".spotify_public_cache")
LOG_FILE = CONFIG_DIR / "spodo.log"


def setup_logging() -> logging.Logger:
    """Configure the root 'spodo' logger with a rotating file handler."""
    root_logger = logging.getLogger("spodo")
    with _LOGGING_LOCK:
        root_logger.setLevel(logging.INFO)
        has_file_handler = any(
            isinstance(h, RotatingFileHandler) for h in root_logger.handlers
        )
        if not has_file_handler:
            try:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                handler = RotatingFileHandler(
                    LOG_FILE,
                    maxBytes=2 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                formatter = logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
                )
                handler.setFormatter(formatter)
                root_logger.addHandler(handler)
            except (PermissionError, OSError):
                if not root_logger.handlers:
                    root_logger.addHandler(logging.NullHandler())
    return root_logger


def _migrate_legacy_dirs(legacy_candidates: list[Path | None]) -> None:
    """Copy settings or bundled tools from legacy config directories if missing."""
    for leg_dir in legacy_candidates:
        if not (leg_dir and leg_dir != CONFIG_DIR):
            continue
        try:
            if not (leg_dir.exists() and leg_dir.is_dir()):
                continue
            items = list(leg_dir.iterdir())
        except (PermissionError, OSError) as exc:
            _logger.warning("Could not scan legacy directory %s: %s", leg_dir, exc)
            continue

        for item in items:
            if item.name.startswith(".write_test"):
                continue
            target = CONFIG_DIR / item.name
            try:
                if target.exists():
                    continue
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)
            except (PermissionError, OSError, shutil.Error) as exc:
                _logger.warning(
                    "Failed to migrate legacy item %s to %s: %s",
                    item,
                    target,
                    exc,
                )


_legacy_candidates: list[Path | None] = [
    Path.home() / ".spooty",
    (Path(os.getenv("APPDATA")) / "spooty") if os.getenv("APPDATA") else None,
    (Path.home() / ".spodo") if (Path.home() / ".spodo") != CONFIG_DIR else None,
]
_migrate_legacy_dirs(_legacy_candidates)

# Load .env from current working directory and configuration directories
load_dotenv()
load_dotenv(CONFIG_DIR / ".env")
for _leg_dir in _legacy_candidates:
    if _leg_dir:
        load_dotenv(_leg_dir / ".env")

DEFAULT_CONFIG: dict[str, Any] = {
    "music_dir": "",
    "client_id": "",
    "client_secret": "",
    "output_format": "mp3",
    "bitrate": "320k",
    "concurrent_downloads": 2,
    "redirect_uri": DEFAULT_REDIRECT_URI,
    "cookie_source": "none",
    "cookie_file": "",
    "language": "en",
    "appearance_mode": "dark",
    "export_m3u8": True,
    "window_geometry": "",
    "filename_template": DEFAULT_FILENAME_TEMPLATE,
    "create_subfolder": True,
    "skip_existing": True,
    "upgrade_existing": False,
    "replace_old_format": True,
    "embed_lyrics": True,
    "save_lrc": False,
    "recent_urls": [],
    "log_expanded": True,
    "normalize_audio": False,
    "speed_limit": "unlimited",
    "notify_on_complete": True,
}


def is_placeholder_credential(value: str) -> bool:
    """Return True if *value* is empty, non-string, or a known placeholder string."""
    if not isinstance(value, str):
        return True
    cleaned = value.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_CREDENTIALS:
        return True
    return lowered.startswith(("your_", "jouw_"))


def has_valid_spotify_credentials(cfg: dict) -> bool:
    """Return True if *cfg* contains non-placeholder Spotify client ID and secret."""
    if not isinstance(cfg, dict):
        return False
    return (
        not is_placeholder_credential(cfg.get("client_id", ""))
        and not is_placeholder_credential(cfg.get("client_secret", ""))
    )


def _detect_windows_music_dir() -> str:
    """Query Windows registry for the user's configured Music folder."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        subkeys = (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        )
        for subkey in subkeys:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                    raw_path, _ = winreg.QueryValueEx(key, "My Music")
                if isinstance(raw_path, str) and raw_path.strip():
                    expanded = os.path.expanduser(os.path.expandvars(raw_path.strip()))
                    candidate = Path(expanded)
                    if candidate.is_dir():
                        return str(candidate)
            except (FileNotFoundError, OSError):
                continue
    except Exception as exc:
        _logger.debug("Windows music directory registry lookup failed: %s", exc)
    return ""


def _detect_xdg_music_dir() -> str:
    """Read XDG_MUSIC_DIR from ~/.config/user-dirs.dirs on Linux."""
    if not sys.platform.startswith("linux"):
        return ""
    user_dirs = Path.home() / ".config" / "user-dirs.dirs"
    if not user_dirs.is_file():
        return ""
    try:
        content = user_dirs.read_text(encoding="utf-8", errors="ignore")
        match = re.search(r'^\s*XDG_MUSIC_DIR\s*=\s*"?([^"\r\n]+)"?', content, re.MULTILINE)
        if match:
            raw_path = match.group(1).strip().replace("$HOME", str(Path.home()))
            expanded = os.path.expanduser(os.path.expandvars(raw_path))
            candidate = Path(expanded)
            if candidate.is_dir():
                return str(candidate)
    except OSError as exc:
        _logger.debug("Failed to read %s: %s", user_dirs, exc)
    return ""


def _detect_music_dir() -> str:
    """Detect the default user music directory across Windows, Linux, and macOS."""
    win_dir = _detect_windows_music_dir()
    if win_dir:
        return win_dir

    xdg_dir = _detect_xdg_music_dir()
    if xdg_dir:
        return xdg_dir

    for name in ("Music", "Muziek"):
        candidate = Path.home() / name
        if candidate.is_dir():
            return str(candidate)
    return ""


def _clamp_concurrent_downloads(value: Any) -> int:
    """Coerce and clamp concurrent_downloads to the valid 1..4 range."""
    try:
        parsed = int(value)
    except (ValueError, TypeError):
        return 2
    return max(1, min(parsed, 4))


def _normalize_recent_urls(raw_value: Any) -> list[dict[str, Any]]:
    """Return a clean list of recent URL entries capped at MAX_RECENT_URLS."""
    if not isinstance(raw_value, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in raw_value:
        if not isinstance(item, dict):
            continue
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        clean_url = raw_url.strip()
        if clean_url in seen_urls:
            continue
        seen_urls.add(clean_url)
        try:
            count = max(0, int(item.get("track_count", 0)))
        except (ValueError, TypeError):
            count = 0
        raw_title = item.get("title")
        raw_cover = item.get("cover_url")
        cleaned.append(
            {
                "url": clean_url,
                "title": raw_title.strip() if isinstance(raw_title, str) else "",
                "track_count": count,
                "cover_url": raw_cover.strip() if isinstance(raw_cover, str) else "",
            }
        )
        if len(cleaned) >= MAX_RECENT_URLS:
            break
    return cleaned


def record_recent_url(
    cfg: dict,
    url: str,
    title: str,
    track_count: int = 0,
    cover_url: str = "",
) -> list[dict]:
    """
    Record a recently fetched Spotify URL in *cfg*, deduplicating by URL,
    prepending the newest entry, capping at MAX_RECENT_URLS, and returning the list.
    """
    existing = _normalize_recent_urls(cfg.get("recent_urls"))
    clean_url = url.strip() if isinstance(url, str) else ""
    if not clean_url:
        cfg["recent_urls"] = existing
        return existing

    try:
        clean_count = max(0, int(track_count))
    except (ValueError, TypeError):
        clean_count = 0

    entry: dict[str, Any] = {
        "url": clean_url,
        "title": title.strip() if isinstance(title, str) else "",
        "track_count": clean_count,
        "cover_url": cover_url.strip() if isinstance(cover_url, str) else "",
    }
    remaining = [item for item in existing if item["url"] != clean_url]
    updated = [entry, *remaining][:MAX_RECENT_URLS]
    cfg["recent_urls"] = updated
    return updated


def load_config() -> dict:
    """
    Load configuration from config.json merged with defaults and environment overrides.
    Never writes back to disk so environment-variable credentials are never persisted.
    """
    cfg = DEFAULT_CONFIG.copy()
    cfg["recent_urls"] = []

    if CONFIG_FILE.is_file():
        try:
            with open(CONFIG_FILE, encoding="utf-8") as fh:
                stored = json.load(fh)
            if isinstance(stored, dict):
                for key, value in stored.items():
                    if value is not None:
                        cfg[key] = value
            else:
                _logger.warning("Ignoring non-object config file at %s", CONFIG_FILE)
        except (json.JSONDecodeError, OSError) as exc:
            _logger.warning("Failed to load config from %s: %s", CONFIG_FILE, exc)

    # Validate field types and ranges
    if not isinstance(cfg.get("music_dir"), str):
        cfg["music_dir"] = ""

    fmt = cfg.get("output_format")
    if not isinstance(fmt, str) or fmt.strip().lower() not in SUPPORTED_FORMATS:
        cfg["output_format"] = DEFAULT_CONFIG["output_format"]
    else:
        cfg["output_format"] = fmt.strip().lower()

    bitrate = cfg.get("bitrate")
    if not isinstance(bitrate, str) or bitrate.strip() not in SUPPORTED_BITRATES:
        cfg["bitrate"] = DEFAULT_CONFIG["bitrate"]
    else:
        cfg["bitrate"] = bitrate.strip()

    cfg["concurrent_downloads"] = _clamp_concurrent_downloads(cfg.get("concurrent_downloads"))

    redirect_uri = cfg.get("redirect_uri")
    if not isinstance(redirect_uri, str) or not redirect_uri.strip():
        cfg["redirect_uri"] = DEFAULT_REDIRECT_URI
    else:
        cfg["redirect_uri"] = redirect_uri.strip()

    cookie_source = cfg.get("cookie_source")
    cfg["cookie_source"] = cookie_source.strip().lower() if isinstance(cookie_source, str) else "none"

    if not isinstance(cfg.get("cookie_file"), str):
        cfg["cookie_file"] = ""

    if not isinstance(cfg.get("window_geometry"), str):
        cfg["window_geometry"] = ""

    cfg["export_m3u8"] = bool(cfg.get("export_m3u8", True))

    tmpl = cfg.get("filename_template")
    if not isinstance(tmpl, str) or not tmpl.strip():
        cfg["filename_template"] = DEFAULT_FILENAME_TEMPLATE
    else:
        cfg["filename_template"] = tmpl.strip()

    cfg["create_subfolder"] = bool(cfg.get("create_subfolder", True))
    cfg["skip_existing"] = bool(cfg.get("skip_existing", True))
    cfg["upgrade_existing"] = bool(cfg.get("upgrade_existing", False))
    cfg["replace_old_format"] = bool(cfg.get("replace_old_format", True))
    cfg["embed_lyrics"] = bool(cfg.get("embed_lyrics", True))
    cfg["save_lrc"] = bool(cfg.get("save_lrc", False))
    cfg["log_expanded"] = bool(cfg.get("log_expanded", True))
    cfg["normalize_audio"] = bool(cfg.get("normalize_audio", False))
    cfg["notify_on_complete"] = bool(cfg.get("notify_on_complete", True))

    speed_limit = cfg.get("speed_limit")
    if isinstance(speed_limit, str):
        cleaned_speed = speed_limit.strip()
        if cleaned_speed.lower() == "unlimited":
            cfg["speed_limit"] = "unlimited"
        elif cleaned_speed.upper() in SPEED_LIMIT_OPTIONS:
            cfg["speed_limit"] = cleaned_speed.upper()
        else:
            cfg["speed_limit"] = DEFAULT_CONFIG["speed_limit"]
    else:
        cfg["speed_limit"] = DEFAULT_CONFIG["speed_limit"]

    cfg["recent_urls"] = _normalize_recent_urls(cfg.get("recent_urls"))

    # Strip placeholder credentials from stored config
    if is_placeholder_credential(cfg.get("client_id", "")):
        cfg["client_id"] = ""
    if is_placeholder_credential(cfg.get("client_secret", "")):
        cfg["client_secret"] = ""

    # Apply environment variable overrides in memory only (highest priority)
    env_id = (os.getenv("SPOTIFY_CLIENT_ID") or "").strip()
    env_secret = (os.getenv("SPOTIFY_CLIENT_SECRET") or "").strip()
    if env_id and not is_placeholder_credential(env_id):
        cfg["client_id"] = env_id
    if env_secret and not is_placeholder_credential(env_secret):
        cfg["client_secret"] = env_secret

    # Auto-detect music directory if unconfigured or missing
    if not cfg["music_dir"] or not Path(cfg["music_dir"]).is_dir():
        detected = _detect_music_dir()
        if detected:
            cfg["music_dir"] = detected

    return cfg


def save_config(cfg: dict) -> None:
    """Atomically save configuration to config.json with restrictive POSIX permissions."""
    to_save = dict(cfg)
    to_save["concurrent_downloads"] = _clamp_concurrent_downloads(
        to_save.get("concurrent_downloads", DEFAULT_CONFIG["concurrent_downloads"])
    )

    # Never persist credentials that came from environment variable overrides
    env_id = (os.getenv("SPOTIFY_CLIENT_ID") or "").strip()
    env_secret = (os.getenv("SPOTIFY_CLIENT_SECRET") or "").strip()
    if env_id and not is_placeholder_credential(env_id) and to_save.get("client_id") == env_id:
        to_save["client_id"] = ""
    if env_secret and not is_placeholder_credential(env_secret) and to_save.get("client_secret") == env_secret:
        to_save["client_secret"] = ""

    tmp_path: Path | None = None
    with _CONFIG_LOCK:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=CONFIG_DIR,
                prefix=".config_",
                suffix=".tmp",
                delete=False,
            ) as tmp_fh:
                tmp_path = Path(tmp_fh.name)
                json.dump(to_save, tmp_fh, indent=2, ensure_ascii=False)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())

            if os.name == "posix":
                os.chmod(tmp_path, 0o600)

            os.replace(tmp_path, CONFIG_FILE)
        except (PermissionError, OSError) as exc:
            _logger.warning("Could not save configuration to %s: %s", CONFIG_FILE, exc)
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass


def get_config_value(key: str, default: Any = None) -> Any:
    """Read a single value from the loaded configuration without writing to disk."""
    cfg = load_config()
    return cfg.get(key, default)


def _safe_nonneg_int(value: Any) -> int:
    """Safely convert *value* to a non-negative integer, returning 0 on error."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _read_history_unlocked() -> list[dict[str, Any]]:
    """Read download history entries from HISTORY_FILE without acquiring _HISTORY_LOCK."""
    if not HISTORY_FILE.is_file():
        return []
    try:
        with open(HISTORY_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            _logger.warning("Ignoring non-list history file at %s", HISTORY_FILE)
            return []
        return [item for item in data if isinstance(item, dict)]
    except (json.JSONDecodeError, OSError) as exc:
        _logger.warning("Failed to load download history from %s: %s", HISTORY_FILE, exc)
        return []


def load_history() -> list[dict[str, Any]]:
    """Safely load download history entries from HISTORY_FILE."""
    with _HISTORY_LOCK:
        return _read_history_unlocked()


def record_download_history(
    *,
    collection_name: str,
    output_format: str,
    bitrate: str,
    downloaded: int,
    skipped: int,
    failed: int,
    output_dir: str = "",
    cancelled: bool = False,
) -> dict[str, Any]:
    """
    Create a timestamped download history entry, prepend it to HISTORY_FILE
    (capped at MAX_HISTORY_ENTRIES) atomically, and return the recorded entry.
    """
    entry: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "collection_name": str(collection_name or "").strip(),
        "output_format": str(output_format or "").strip().lower(),
        "bitrate": str(bitrate or "").strip(),
        "downloaded": _safe_nonneg_int(downloaded),
        "skipped": _safe_nonneg_int(skipped),
        "failed": _safe_nonneg_int(failed),
        "output_dir": str(output_dir or ""),
        "cancelled": bool(cancelled),
    }

    tmp_path: Path | None = None
    with _HISTORY_LOCK:
        existing = _read_history_unlocked()
        updated = [entry, *existing][:MAX_HISTORY_ENTRIES]
        try:
            HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=HISTORY_FILE.parent,
                prefix=".history_",
                suffix=".tmp",
                delete=False,
            ) as tmp_fh:
                tmp_path = Path(tmp_fh.name)
                json.dump(updated, tmp_fh, indent=2, ensure_ascii=False)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())

            if os.name == "posix":
                os.chmod(tmp_path, 0o600)

            os.replace(tmp_path, HISTORY_FILE)
        except (PermissionError, OSError) as exc:
            _logger.warning("Could not save download history to %s: %s", HISTORY_FILE, exc)
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    return entry


def clear_download_history() -> None:
    """Remove the persisted download history file if it exists."""
    with _HISTORY_LOCK:
        try:
            HISTORY_FILE.unlink(missing_ok=True)
        except (PermissionError, OSError) as exc:
            _logger.warning("Could not clear download history at %s: %s", HISTORY_FILE, exc)
