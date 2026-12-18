"""
Spodo - Pure UI helper functions (Tk/CustomTkinter-free).

All functions in this module are pure or lightweight filesystem-only utilities
so they can be unit-tested headlessly without initializing a GUI toolkit.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from string import Formatter
from typing import Any
from urllib.parse import urlparse

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[a-zA-Z]|\][^\x07]*\x07)")

_SPOTIFY_URL_PATTERNS = (
    re.compile(
        r"https?://open\.spotify\.com/(?:intl-[a-zA-Z0-9-]+/)?"
        r"(?:track|album|playlist)/[a-zA-Z0-9]+(?:\?[^\s<>'\"()\[\]]*)?"
    ),
    re.compile(
        r"(?<!\S)open\.spotify\.com/(?:intl-[a-zA-Z0-9-]+/)?"
        r"(?:track|album|playlist)/[a-zA-Z0-9]+(?:\?[^\s<>'\"()\[\]]*)?"
    ),
    re.compile(
        r"https?://(?:spotify\.link|spoti\.fi)/[a-zA-Z0-9_-]+(?:\?[^\s<>'\"()\[\]]*)?"
    ),
    re.compile(
        r"(?<!\S)(?:spotify\.link|spoti\.fi)/[a-zA-Z0-9_-]+(?:\?[^\s<>'\"()\[\]]*)?"
    ),
    re.compile(r"spotify:(?:track|album|playlist):[a-zA-Z0-9]+"),
)

_GEOMETRY_RE = re.compile(r"^\s*(\d+)x(\d+)(?:([+-]-?\d+)([+-]-?\d+))?\s*$")

_PLACEHOLDER_VALUES = frozenset(
    {
        "your_client_id_here",
        "jouw_client_id_hier",
        "your_client_secret_here",
        "jouw_client_secret_hier",
    }
)

_VALID_FORMATS = frozenset({"mp3", "flac", "ogg", "opus", "m4a", "wav"})
_LOSSLESS_FORMATS = frozenset({"flac", "wav"})
_VALID_BITRATES = frozenset({"128k", "192k", "256k", "320k"})
_VALID_SPEED_LIMITS = frozenset({"unlimited", "1M", "2M", "5M", "10M"})

_BITRATE_DIGITS_RE = re.compile(r"\d+")
_TRAILING_URL_PUNCT = ".,!;:)]>\"'"
_ALL_SPOTIFY_URLS_RE = re.compile(
    r"(?:"
    r"(?:https?://|(?<![a-zA-Z0-9._/-]))"
    r"(?:open|play)\.spotify\.com/"
    r"(?:intl-[a-zA-Z0-9-]+/)?"
    r"(?:user/[^/\s<>'\"()\[\]]+/)?"
    r"(?:track|album|playlist)/[a-zA-Z0-9]+"
    r"(?:\?[^\s<>'\"()\[\]]*)?"
    r"|"
    r"(?:https?://|(?<![a-zA-Z0-9._/-]))"
    r"(?:spotify\.link|spoti\.fi)/[a-zA-Z0-9_-]+"
    r"(?:\?[^\s<>'\"()\[\]]*)?"
    r"|"
    r"(?<![a-zA-Z0-9_:])"
    r"spotify:(?:user:[^:\s<>'\"()\[\]]+:)?(?:track|album|playlist):[a-zA-Z0-9]+"
    r")"
)
_BARE_SPOTIFY_HOSTS = (
    "open.spotify.com/",
    "play.spotify.com/",
    "spotify.link/",
    "spoti.fi/",
)
_ARTWORK_OVERHEAD_MB = 0.15

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_TEMPLATE_FORMATTER = Formatter()

_SAMPLE_PREVIEW_TRACK: dict[str, Any] = {
    "name": "Get Lucky",
    "artists": "Daft Punk, Pharrell Williams",
    "album": "Random Access Memories",
    "album_artist": "Daft Punk",
    "track_number": 8,
    "disc_number": 1,
    "release_date": "2013-05-17",
}
_SAMPLE_TEMPLATE_FIELDS: dict[str, Any] = {
    "name": _SAMPLE_PREVIEW_TRACK["name"],
    "title": _SAMPLE_PREVIEW_TRACK["name"],
    "artists": _SAMPLE_PREVIEW_TRACK["artists"],
    "artist": _SAMPLE_PREVIEW_TRACK["artists"],
    "primary_artist": _SAMPLE_PREVIEW_TRACK["artists"].split(",", 1)[0].strip(),
    "album": _SAMPLE_PREVIEW_TRACK["album"],
    "album_artist": _SAMPLE_PREVIEW_TRACK["album_artist"],
    "track_number": _SAMPLE_PREVIEW_TRACK["track_number"],
    "disc_number": _SAMPLE_PREVIEW_TRACK["disc_number"],
    "release_date": _SAMPLE_PREVIEW_TRACK["release_date"],
    "year": _SAMPLE_PREVIEW_TRACK["release_date"][:4],
}
_DEFAULT_PREVIEW_STEM = (
    f"{_SAMPLE_PREVIEW_TRACK['artists']} - {_SAMPLE_PREVIEW_TRACK['name']}"
)

_SORT_FIELD_MAP: dict[str, str] = {
    "title": "name",
    "artist": "artists",
    "album": "album",
    "duration": "duration_ms",
}

_CSV_HEADERS: list[str] = [
    "#",
    "Title",
    "Artists",
    "Album",
    "Duration",
    "Release Date",
    "ISRC",
    "Spotify URL",
]


def _safe_non_negative_int(value: Any) -> int:
    """Safely convert a value to a non-negative integer, returning 0 on failure."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def format_duration(ms: int | None) -> str:
    """Format milliseconds into ``m:ss`` safely (handles None, negative, or invalid inputs)."""
    safe_ms = _safe_non_negative_int(ms)
    total_sec = safe_ms // 1000
    minutes, seconds = divmod(total_sec, 60)
    return f"{minutes}:{seconds:02d}"


def format_total_duration(tracks: list[dict]) -> str:
    """Format the combined duration of a list of tracks (e.g. '42m 15s' or '1h 12m')."""
    total_ms = 0
    for track in tracks or []:
        if isinstance(track, dict):
            total_ms += _safe_non_negative_int(track.get("duration_ms"))

    total_sec = total_ms // 1000
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)

    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def filter_track_indices(tracks: list[dict], query: str) -> list[int]:
    """Return 0-based indices of tracks matching ``query`` across name, artists, or album."""
    if not tracks:
        return []
    needle = (query or "").strip().lower()
    if not needle:
        return list(range(len(tracks)))

    matches: list[int] = []
    for idx, track in enumerate(tracks):
        if not isinstance(track, dict):
            continue
        name = str(track.get("name") or "")
        artists = str(track.get("artists") or "")
        album = str(track.get("album") or "")
        haystack = f"{name} {artists} {album}".lower()
        if needle in haystack:
            matches.append(idx)
    return matches


def extract_spotify_url(text: str) -> str | None:
    """Extract a Spotify URL or URI from arbitrary text (including share snippets)."""
    if not text or not isinstance(text, str):
        return None

    for pattern in _SPOTIFY_URL_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        found = match.group(0).rstrip(".,!;:")
        if found.startswith(("open.spotify.com/", "spotify.link/", "spoti.fi/")):
            return f"https://{found}"
        return found
    return None


def format_cookie_badge(
    cookie_source: str,
    cookie_file: str,
    saved_count: int,
) -> tuple[str, str]:
    """
    Build a concise cookie status badge label and semantic severity.

    Returns ``(badge_text, kind)`` where ``kind`` is one of ``"ok"``, ``"warn"``,
    or ``"neutral"``.
    """
    src = (cookie_source or "none").strip().lower()
    count = max(0, _safe_non_negative_int(saved_count))

    if src in ("", "none"):
        return ("🍪 Cookies: None", "neutral")

    if src == "file":
        cleaned_file = (cookie_file or "").strip()
        if not cleaned_file:
            return ("🍪 Cookies: No file", "warn")
        file_name = Path(cleaned_file).name or "cookies.txt"
        if count > 0:
            return (f"🍪 {file_name} ({count})", "ok")
        if not Path(cleaned_file).is_file():
            return (f"🍪 {file_name} (missing)", "warn")
        return (f"🍪 {file_name} (0)", "warn")

    label = src.capitalize()
    if count > 0:
        return (f"🍪 {label} ({count})", "ok")
    return (f"🍪 {label} (not synced)", "warn")


def map_oauth_error(exc: Exception, redirect_uri: str) -> str:
    """Convert raw Spotipy / OAuth / socket exceptions into a clear user-facing message."""
    raw = strip_ansi(str(exc)).strip()
    lower = raw.lower()
    uri = (redirect_uri or "http://127.0.0.1:3001/api/callback").strip()

    if "10048" in raw or "address already in use" in lower:
        parsed_port = urlparse(uri).port or 3001
        return (
            f"Port {parsed_port} is already in use "
            "(another login window may still be open)."
        )
    if "invalid_client" in lower:
        return (
            "Invalid Client ID or Client Secret. "
            "Check your Spotify Developer App credentials in Settings."
        )
    if ("redirect" in lower and "mismatch" in lower) or "invalid_redirect_uri" in lower:
        return (
            "Redirect URI does not match your Spotify Developer Dashboard "
            f"(configured: {uri})."
        )
    if "access_denied" in lower:
        return "Spotify login was cancelled or access was denied."
    if "timed out" in lower or "timeout" in lower:
        return "Connection to Spotify timed out. Check your internet connection and try again."

    return raw or type(exc).__name__


def compute_download_progress(
    completed: int,
    failed: int,
    total: int,
    cancelled: bool = False,
) -> tuple[float, str]:
    """
    Compute normalized progress ``[0.0, 1.0]`` and a progress label.

    Never jumps to 1.0 when cancelled before all tracks have finished.
    """
    safe_total = _safe_non_negative_int(total)
    safe_completed = _safe_non_negative_int(completed)
    safe_failed = _safe_non_negative_int(failed)

    if safe_total <= 0:
        progress = 0.0
    else:
        processed = min(safe_completed + safe_failed, safe_total)
        progress = max(0.0, min(1.0, processed / safe_total))

    failed_suffix = f" ({safe_failed} failed)" if safe_failed > 0 else ""
    if cancelled:
        label = f"Stopped — {safe_completed} / {safe_total} downloaded{failed_suffix}"
    else:
        label = f"{safe_completed} / {safe_total} downloaded{failed_suffix}"

    return progress, label


def _format_seconds_short(seconds: int) -> str:
    """Format a non-negative second count as a compact human-readable duration."""
    safe = max(0, int(seconds))
    hours, rem = divmod(safe, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_eta(elapsed_seconds: float, done_count: int, total_count: int) -> str:
    """Format elapsed time or estimated remaining time during downloads."""
    if total_count <= 0 or elapsed_seconds < 0:
        return ""

    elapsed_int = int(elapsed_seconds)
    if done_count <= 0:
        return f"Elapsed {_format_seconds_short(elapsed_int)}" if elapsed_int > 0 else ""

    if done_count >= total_count:
        return f"Elapsed {_format_seconds_short(elapsed_int)}"

    remaining_tracks = total_count - done_count
    avg_per_track = elapsed_seconds / done_count
    eta_seconds = max(1, round(avg_per_track * remaining_tracks))
    return f"ETA ~{_format_seconds_short(eta_seconds)}"


def validate_settings(raw: dict) -> list[str]:
    """Validate raw settings values and return a list of human-readable error strings."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        return ["Settings payload must be a dictionary."]

    client_id = str(raw.get("client_id") or "").strip()
    client_secret = str(raw.get("client_secret") or "").strip()
    if client_id.lower() in _PLACEHOLDER_VALUES:
        client_id = ""
    if client_secret.lower() in _PLACEHOLDER_VALUES:
        client_secret = ""
    if bool(client_id) != bool(client_secret):
        errors.append(
            "Both Spotify Client ID and Client Secret are required together "
            "(or leave both blank for Public Mode)."
        )

    redirect_uri = str(raw.get("redirect_uri") or "").strip()
    if redirect_uri and not redirect_uri.lower().startswith(("http://", "https://")):
        errors.append("Redirect URI must start with http:// or https://.")

    cookie_source = str(raw.get("cookie_source") or "none").strip().lower()
    cookie_file = str(raw.get("cookie_file") or "").strip()
    if cookie_source == "file":
        if not cookie_file:
            errors.append("Please select a cookies.txt file when Cookie Source is set to 'file'.")
        elif not Path(cookie_file).is_file():
            errors.append(f"Selected cookie file does not exist: {cookie_file}")

    raw_concurrent = raw.get("concurrent_downloads", 2)
    try:
        if isinstance(raw_concurrent, bool):
            raise ValueError("bool is not a valid concurrency")
        concurrent = int(raw_concurrent)
        if not (1 <= concurrent <= 4):
            errors.append("Concurrent downloads must be between 1 and 4.")
    except (TypeError, ValueError):
        errors.append("Concurrent downloads must be a number between 1 and 4.")

    output_format = str(raw.get("output_format") or "mp3").strip().lower()
    if output_format not in _VALID_FORMATS:
        errors.append(f"Unsupported audio format: {output_format}")

    bitrate = str(raw.get("bitrate") or "320k").strip().lower()
    if bitrate not in _VALID_BITRATES:
        errors.append(f"Unsupported audio bitrate: {bitrate}")

    raw_template = raw.get("filename_template")
    if raw_template is not None:
        if not isinstance(raw_template, str):
            errors.append("Filename template must be a string.")
        elif raw_template.strip():
            template_error = _validate_filename_template(raw_template.strip())
            if template_error:
                errors.append(template_error)

    raw_speed = raw.get("speed_limit")
    if raw_speed is not None:
        if not isinstance(raw_speed, str):
            errors.append(f"Unsupported download speed limit: {raw_speed}")
        else:
            speed_limit = raw_speed.strip()
            if speed_limit:
                normalized_speed = (
                    "unlimited" if speed_limit.lower() == "unlimited" else speed_limit
                )
                if normalized_speed not in _VALID_SPEED_LIMITS:
                    errors.append(f"Unsupported download speed limit: {speed_limit}")

    return errors


def truncate_middle(text: str, max_len: int = 48) -> str:
    """Truncate long text (e.g. file paths) in the middle using an ellipsis."""
    if not text:
        return ""
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len < 5:
        return text[:max_len]

    ellipsis = "…"
    keep = max_len - len(ellipsis)
    head = keep // 2
    tail = keep - head
    return f"{text[:head]}{ellipsis}{text[-tail:]}"


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from text using a pre-compiled regex."""
    if not text:
        return ""
    return _ANSI_ESCAPE_RE.sub("", str(text))


def clamp_geometry(
    geometry: str,
    screen_w: int,
    screen_h: int,
    min_w: int = 800,
    min_h: int = 600,
) -> str | None:
    """
    Parse a Tk geometry string (``WxH`` or ``WxH+X+Y``) and clamp it within screen bounds.

    Returns ``None`` if the geometry string is empty, malformed, or screen dimensions are invalid.
    """
    if not geometry or not isinstance(geometry, str):
        return None
    if screen_w <= 0 or screen_h <= 0:
        return None

    match = _GEOMETRY_RE.match(geometry)
    if not match:
        return None

    width = int(match.group(1))
    height = int(match.group(2))
    raw_x = match.group(3)
    raw_y = match.group(4)

    effective_min_w = min(min_w, screen_w)
    effective_min_h = min(min_h, screen_h)
    clamped_w = max(effective_min_w, min(width, screen_w))
    clamped_h = max(effective_min_h, min(height, screen_h))

    if raw_x is not None and raw_y is not None:
        # Handle Tk offsets like '+100', '-20', or '+-10'
        x_val = int(raw_x[1:]) if raw_x.startswith("+-") else int(raw_x)
        y_val = int(raw_y[1:]) if raw_y.startswith("+-") else int(raw_y)
        clamped_x = max(0, min(x_val, screen_w - clamped_w))
        clamped_y = max(0, min(y_val, screen_h - clamped_h))
        return f"{clamped_w}x{clamped_h}+{clamped_x}+{clamped_y}"

    return f"{clamped_w}x{clamped_h}"


def _validate_filename_template(template: str) -> str | None:
    """Validate a filename template against supported sample fields; return error message or None."""
    try:
        parsed = list(_TEMPLATE_FORMATTER.parse(template))
    except ValueError as exc:
        return f"Invalid filename template syntax: {exc}"

    for _, field_name, _, _ in parsed:
        if field_name is None:
            continue
        if not field_name or field_name.isdigit():
            return (
                "Filename template cannot use positional placeholders like '{}'. "
                "Use named fields such as {artists}, {title}, {album}, or {track_number:02d}."
            )
        if field_name not in _SAMPLE_TEMPLATE_FIELDS:
            return (
                f"Unknown filename template placeholder '{{{field_name}}}'. "
                "Supported: {artist}, {artists}, {title}, {name}, {album}, "
                "{album_artist}, {track_number}, {disc_number}, {year}, {release_date}."
            )

    try:
        rendered = template.format(**_SAMPLE_TEMPLATE_FIELDS)
    except (KeyError, ValueError, IndexError) as exc:
        return f"Invalid filename template format: {exc}"

    cleaned = _INVALID_FILENAME_CHARS_RE.sub("", rendered).strip(". ")
    if not cleaned:
        return "Filename template produces an empty filename."
    return None


def sort_track_indices(
    tracks: list[dict[str, Any]],
    sort_key: str | None,
    descending: bool = False,
) -> list[int]:
    """
    Return 0-based track indices sorted by ``sort_key`` with stable original-index tie-breaking.

    Supported keys: ``"title"`` (``name``), ``"artist"`` (``artists``),
    ``"album"`` (``album``), ``"duration"`` (``duration_ms``), and ``"original"``.
    When ``sort_key`` is ``None`` or unrecognized, original order is returned.
    """
    if not tracks:
        return []

    indices = list(range(len(tracks)))
    if sort_key is None or not isinstance(sort_key, str):
        return indices

    normalized_key = sort_key.strip().lower()
    if normalized_key == "original":
        return list(reversed(indices)) if descending else indices

    field = _SORT_FIELD_MAP.get(normalized_key)
    if field is None:
        return indices

    if normalized_key == "duration":
        return sorted(
            indices,
            key=lambda idx: _safe_non_negative_int(
                tracks[idx].get(field) if isinstance(tracks[idx], dict) else 0
            ),
            reverse=descending,
        )

    return sorted(
        indices,
        key=lambda idx: str(
            (tracks[idx].get(field) if isinstance(tracks[idx], dict) else "") or ""
        )
        .strip()
        .casefold(),
        reverse=descending,
    )


def format_filename_preview(template: str, output_format: str = "mp3") -> str:
    """Render a realistic sample filename preview for ``template`` with ``output_format`` extension."""
    ext = (
        (output_format or "mp3").strip().lower().lstrip(".")
        if isinstance(output_format, str)
        else "mp3"
    )
    if not ext:
        ext = "mp3"

    stem = _DEFAULT_PREVIEW_STEM
    if isinstance(template, str) and template.strip():
        cleaned_template = template.strip()
        if _validate_filename_template(cleaned_template) is None:
            rendered = cleaned_template.format(**_SAMPLE_TEMPLATE_FIELDS)
            sanitized = _INVALID_FILENAME_CHARS_RE.sub("", rendered).strip(". ")
            if sanitized:
                stem = sanitized

    return f"{stem}.{ext}"


def export_tracks_csv(tracks: list[dict[str, Any]], file_path: Path | str) -> int:
    """
    Export track metadata to a UTF-8 with BOM (Excel-friendly) CSV file.

    Returns the number of track rows written (excluding the header row).
    """
    target = Path(file_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    written = 0
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(_CSV_HEADERS)
        for track in tracks or []:
            if not isinstance(track, dict):
                continue
            written += 1
            track_id = str(track.get("id") or "").strip()
            spotify_url = (
                f"https://open.spotify.com/track/{track_id}"
                if track_id
                else str(track.get("spotify_url") or track.get("url") or "").strip()
            )
            writer.writerow(
                [
                    written,
                    str(track.get("name") or ""),
                    str(track.get("artists") or ""),
                    str(track.get("album") or ""),
                    format_duration(track.get("duration_ms")),
                    str(track.get("release_date") or ""),
                    str(track.get("isrc") or ""),
                    spotify_url,
                ]
            )

    return written


def normalize_recent_urls(entries: Any, limit: int = 10) -> list[dict[str, Any]]:
    """
    Normalize raw recent-URL config entries into a deduplicated list of dicts.

    Each normalized entry has keys ``url``, ``title``, ``track_count``, and ``cover_url``.
    Malformed or empty entries are ignored, and the result is capped at ``limit``.
    """
    max_items = _safe_non_negative_int(limit)
    if max_items <= 0 or not isinstance(entries, (list, tuple)):
        return []

    normalized: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_url = entry.get("url")
        if not isinstance(raw_url, str):
            continue
        url = raw_url.strip()
        if not url or url in seen_urls:
            continue

        raw_title = entry.get("title")
        title = (
            raw_title.strip()
            if isinstance(raw_title, str) and raw_title.strip()
            else url
        )
        raw_cover = entry.get("cover_url")
        cover_url = raw_cover.strip() if isinstance(raw_cover, str) else ""

        seen_urls.add(url)
        normalized.append(
            {
                "url": url,
                "title": title,
                "track_count": _safe_non_negative_int(entry.get("track_count")),
                "cover_url": cover_url,
            }
        )
        if len(normalized) >= max_items:
            break

    return normalized


def build_summary_text(
    completed: int,
    skipped: int,
    failed: int,
    cancelled: bool = False,
    upgraded: int = 0,
) -> str:
    """Build a concise download summary banner string."""
    safe_completed = _safe_non_negative_int(completed)
    safe_skipped = _safe_non_negative_int(skipped)
    safe_failed = _safe_non_negative_int(failed)
    safe_upgraded = _safe_non_negative_int(upgraded)

    parts: list[str] = []
    if safe_completed > 0 or safe_upgraded == 0:
        parts.append(f"{safe_completed} downloaded")
    if safe_upgraded > 0:
        parts.append(f"{safe_upgraded} upgraded")
    if safe_skipped > 0:
        parts.append(f"{safe_skipped} skipped")
    if safe_failed > 0:
        parts.append(f"{safe_failed} failed")

    summary = " • ".join(parts)
    if cancelled:
        return f"Stopped early — {summary}"
    return summary


def format_quality_pill(output_format: str, bitrate: str, workers: int) -> str:
    """Format a compact header quality pill such as ``'MP3 • 320k • 2T'``."""
    fmt = (
        (output_format or "mp3").strip().lower()
        if isinstance(output_format, str)
        else "mp3"
    )
    fmt = fmt or "mp3"
    fmt_label = fmt.upper()

    if fmt in _LOSSLESS_FORMATS:
        quality_label = "Lossless"
    else:
        cleaned_bitrate = (
            (bitrate or "320k").strip() if isinstance(bitrate, str) else "320k"
        )
        quality_label = cleaned_bitrate or "320k"

    safe_workers = max(1, _safe_non_negative_int(workers))
    return f"{fmt_label} • {quality_label} • {safe_workers}T"


def _effective_kbps(output_format: str, bitrate: str) -> int:
    """Resolve effective audio bitrate in kbps for download size estimation."""
    fmt = (
        (output_format or "mp3").strip().lower()
        if isinstance(output_format, str)
        else "mp3"
    )
    if fmt == "flac":
        return 950
    if fmt == "wav":
        return 1411

    if isinstance(bitrate, str):
        match = _BITRATE_DIGITS_RE.search(bitrate)
        if match:
            parsed = int(match.group(0))
            if parsed > 0:
                return parsed
    return 192


def estimate_download_size_mb(
    tracks: list[dict[str, Any]],
    output_format: str = "mp3",
    bitrate: str = "320k",
) -> float:
    """
    Estimate total download size in MiB for ``tracks`` at the requested format/bitrate.

    Uses ``(total_sec * kbps * 1000 / 8) / (1024 * 1024)`` plus ~0.15 MiB per track
    for embedded cover art and metadata tags. Returns ``0.0`` for an empty track list.
    """
    if not tracks:
        return 0.0

    total_ms = 0
    track_count = 0
    for track in tracks:
        if not isinstance(track, dict):
            continue
        track_count += 1
        total_ms += _safe_non_negative_int(track.get("duration_ms"))

    if track_count == 0:
        return 0.0

    kbps = _effective_kbps(output_format, bitrate)
    total_sec = total_ms / 1000.0
    audio_mb = (total_sec * kbps * 1000.0 / 8.0) / (1024.0 * 1024.0)
    return audio_mb + (_ARTWORK_OVERHEAD_MB * track_count)


def format_size_estimate(size_mb: float) -> str:
    """Format an estimated size in MiB into a concise human-readable string."""
    if isinstance(size_mb, bool):
        return ""
    try:
        value = float(size_mb)
    except (TypeError, ValueError):
        return ""

    if value <= 0.0:
        return ""
    if value < 1.0:
        return "< 1 MB"
    if value < 10.0:
        return f"~{value:.1f} MB"
    if value < 1024.0:
        return f"~{value:.0f} MB"
    return f"~{value / 1024.0:.1f} GB"


def extract_all_spotify_urls(text: str) -> list[str]:
    """
    Extract all unique Spotify URLs and URIs from free-form text in appearance order.

    Supports ``open.spotify.com``, ``play.spotify.com``, ``spotify.link``,
    ``spoti.fi``, and ``spotify:...`` URIs, stripping trailing punctuation.
    """
    if not text or not isinstance(text, str):
        return []

    results: list[str] = []
    seen: set[str] = set()
    for match in _ALL_SPOTIFY_URLS_RE.finditer(text):
        found = match.group(0).rstrip(_TRAILING_URL_PUNCT)
        if found.endswith("?"):
            found = found[:-1]
        if found.startswith(_BARE_SPOTIFY_HOSTS):
            found = f"https://{found}"
        if found and found not in seen:
            seen.add(found)
            results.append(found)
    return results


def filter_tracks_by_status(
    indices: list[int],
    existing_indices: set[int],
    failed_indices: set[int],
    status_filter: str = "all",
    upgradeable_indices: set[int] | None = None,
) -> list[int]:
    """Filter track indices by local/missing/failed/upgrade status."""
    base = list(indices or [])
    mode = (
        status_filter.strip().lower()
        if isinstance(status_filter, str)
        else "all"
    )
    existing = existing_indices or set()
    failed = failed_indices or set()
    upgradeable = upgradeable_indices or set()

    if mode == "missing":
        return [i for i in base if i not in existing]
    if mode == "local":
        return [i for i in base if i in existing]
    if mode == "failed":
        return [i for i in base if i in failed]
    if mode in ("upgrade", "upgradeable"):
        return [i for i in base if i in upgradeable]
    return base


def format_local_audio_badge(info: dict[str, Any] | None) -> str:
    """Format a concise human-readable quality badge for a scanned local audio file."""
    if not info or not isinstance(info, dict):
        return ""

    if info.get("corrupt"):
        return "Corrupt / incomplete"

    raw_fmt = info.get("format") or info.get("ext") or ""
    fmt = str(raw_fmt).strip().lstrip(".").lower() if isinstance(raw_fmt, str) else ""
    if not fmt:
        raw_path = info.get("path")
        if isinstance(raw_path, (str, Path)) and str(raw_path).strip():
            fmt = Path(raw_path).suffix.lstrip(".").lower()

    fmt_label = fmt.upper()
    raw_lossless = info.get("is_lossless")
    is_lossless = (
        bool(raw_lossless) if raw_lossless is not None else (fmt in _LOSSLESS_FORMATS)
    )
    if is_lossless:
        return f"{fmt_label} • Lossless" if fmt_label else "Lossless"

    bitrate_kbps = _safe_non_negative_int(info.get("bitrate_kbps"))
    if bitrate_kbps > 0:
        return f"{fmt_label} • {bitrate_kbps}k" if fmt_label else f"{bitrate_kbps}k"

    return fmt_label


def summarize_history_stats(history: list[dict[str, Any]]) -> dict[str, int]:
    """Safely aggregate session and track counts across download history entries."""
    stats = {"sessions": 0, "downloaded": 0, "skipped": 0, "failed": 0}
    if not isinstance(history, (list, tuple)):
        return stats

    for entry in history:
        if not isinstance(entry, dict):
            continue
        stats["sessions"] += 1
        raw_downloaded = (
            entry.get("downloaded")
            if "downloaded" in entry
            else entry.get("completed")
        )
        stats["downloaded"] += _safe_non_negative_int(raw_downloaded)
        stats["skipped"] += _safe_non_negative_int(entry.get("skipped"))
        stats["failed"] += _safe_non_negative_int(entry.get("failed"))

    return stats
