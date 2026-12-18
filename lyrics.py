"""
Spodo - Lyrics fetching and LRC export via LRCLIB.
Provides thread-safe LRU-cached lookups against https://lrclib.net/api/
with exact lookup + duration-aware search fallback and atomic .lrc file writing.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger("spodo.lyrics")

_LRCLIB_GET_URL = "https://lrclib.net/api/get"
_LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
_USER_AGENT = "Spodo/2.0 (https://github.com/jente509/spodo)"
_LYRICS_CACHE_MAX = 256

_DEFAULT_HTTP_SESSION = requests.Session()
_CACHE_LOCK = threading.Lock()
_LYRICS_CACHE: OrderedDict[tuple[str, str, str, int | None], LyricsResult | None] = OrderedDict()


@dataclass(slots=True)
class LyricsResult:
    """Lyrics payload returned from LRCLIB."""

    plain: str = ""
    synced: str = ""
    instrumental: bool = False
    source: str = "lrclib"

    @property
    def best_text(self) -> str:
        """Return synced lyrics when available, otherwise plain lyrics."""
        return (self.synced.strip() or self.plain.strip())

    @property
    def has_lyrics(self) -> bool:
        """Return True if non-empty synced or plain lyrics are available."""
        return bool(self.best_text)


def clear_lyrics_cache() -> None:
    """Clear the in-memory LRU lyrics cache."""
    with _CACHE_LOCK:
        _LYRICS_CACHE.clear()


def _cache_get(key: tuple[str, str, str, int | None]) -> tuple[bool, LyricsResult | None]:
    """Retrieve a cached entry, promoting it as most-recently-used on hit."""
    with _CACHE_LOCK:
        if key in _LYRICS_CACHE:
            _LYRICS_CACHE.move_to_end(key)
            return True, _LYRICS_CACHE[key]
    return False, None


def _cache_set(key: tuple[str, str, str, int | None], value: LyricsResult | None) -> None:
    """Insert or update a cached entry while enforcing the bounded LRU size."""
    with _CACHE_LOCK:
        _LYRICS_CACHE[key] = value
        _LYRICS_CACHE.move_to_end(key)
        while len(_LYRICS_CACHE) > _LYRICS_CACHE_MAX:
            _LYRICS_CACHE.popitem(last=False)


def _parse_duration_seconds(duration_ms: Any) -> int | None:
    """Convert Spotify duration_ms to rounded positive seconds, or None."""
    try:
        ms = float(duration_ms)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    secs = round(ms / 1000.0)
    return secs if secs > 0 else None


def _build_result_from_payload(payload: dict[str, Any]) -> LyricsResult | None:
    """Parse an LRCLIB JSON entry into a LyricsResult, or None if no usable lyrics."""
    plain = payload.get("plainLyrics")
    synced = payload.get("syncedLyrics")
    instrumental = bool(payload.get("instrumental", False))

    result = LyricsResult(
        plain=plain.strip() if isinstance(plain, str) else "",
        synced=synced.strip() if isinstance(synced, str) else "",
        instrumental=instrumental,
        source="lrclib",
    )
    if not result.has_lyrics:
        return None
    return result


def _pick_best_search_match(
    entries: list[Any], target_duration: int | None
) -> LyricsResult | None:
    """
    Pick the best duration-matching entry from /api/search results,
    preferring synced lyrics when the duration delta is <= 10 seconds.
    """
    candidates: list[tuple[tuple[int, int, float, int], LyricsResult]] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        result = _build_result_from_payload(entry)
        if result is None:
            continue

        has_synced = bool(result.synced)
        if target_duration is not None and target_duration > 0:
            raw_dur = entry.get("duration")
            try:
                cand_dur = float(raw_dur) if raw_dur is not None else -1.0
            except (TypeError, ValueError):
                cand_dur = -1.0
            delta = abs(cand_dur - target_duration) if cand_dur > 0 else 9999.0
            within_window = delta <= 10.0
            rank = (
                0 if within_window else 1,
                0 if (within_window and has_synced) else 1,
                delta,
                0 if has_synced else 1,
            )
        else:
            rank = (0, 0 if has_synced else 1, 0.0, 0 if has_synced else 1)

        candidates.append((rank, result))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def fetch_lyrics(
    track: dict[str, Any],
    *,
    session: requests.Session | None = None,
    timeout: float = 6.0,
) -> LyricsResult | None:
    """
    Fetch plain and/or synced lyrics for *track* from LRCLIB.
    Uses a bounded thread-safe LRU cache (256 entries) and falls back from
    /api/get to /api/search on 404. Never raises on network or parsing errors,
    and never negatively caches transient failures.
    """
    if not isinstance(track, dict):
        return None

    track_name = str(track.get("name") or "").strip()
    raw_artists = str(track.get("artists") or "").strip()
    artist_name = raw_artists.split(",", 1)[0].strip() if raw_artists else ""
    album_name = str(track.get("album") or "").strip()
    duration = _parse_duration_seconds(track.get("duration_ms"))

    if not track_name or not artist_name:
        return None

    cache_key = (
        artist_name.lower(),
        track_name.lower(),
        album_name.lower(),
        duration,
    )
    hit, cached_val = _cache_get(cache_key)
    if hit:
        return cached_val

    http = session or _DEFAULT_HTTP_SESSION
    headers = {"User-Agent": _USER_AGENT}
    params: dict[str, Any] = {
        "track_name": track_name,
        "artist_name": artist_name,
    }
    if album_name:
        params["album_name"] = album_name
    if duration is not None:
        params["duration"] = duration

    try:
        resp = http.get(_LRCLIB_GET_URL, params=params, headers=headers, timeout=timeout)
    except Exception as exc:
        logger.debug("LRCLIB /api/get request failed for %s - %s: %s", artist_name, track_name, exc)
        return None

    if resp.status_code == 200:
        try:
            payload = resp.json()
        except Exception as exc:
            logger.debug("LRCLIB /api/get invalid JSON for %s - %s: %s", artist_name, track_name, exc)
            return None
        if not isinstance(payload, dict):
            return None
        result = _build_result_from_payload(payload)
        _cache_set(cache_key, result)
        return result

    if resp.status_code != 404:
        logger.debug(
            "LRCLIB /api/get returned HTTP %s for %s - %s",
            resp.status_code,
            artist_name,
            track_name,
        )
        return None

    # 404 on exact match -> fallback to /api/search
    search_params = {
        "track_name": track_name,
        "artist_name": artist_name,
    }
    try:
        search_resp = http.get(
            _LRCLIB_SEARCH_URL,
            params=search_params,
            headers=headers,
            timeout=timeout,
        )
    except Exception as exc:
        logger.debug(
            "LRCLIB /api/search request failed for %s - %s: %s",
            artist_name,
            track_name,
            exc,
        )
        return None

    if search_resp.status_code == 404:
        _cache_set(cache_key, None)
        return None

    if search_resp.status_code != 200:
        logger.debug(
            "LRCLIB /api/search returned HTTP %s for %s - %s",
            search_resp.status_code,
            artist_name,
            track_name,
        )
        return None

    try:
        entries = search_resp.json()
    except Exception as exc:
        logger.debug(
            "LRCLIB /api/search invalid JSON for %s - %s: %s",
            artist_name,
            track_name,
            exc,
        )
        return None

    if not isinstance(entries, list):
        return None

    best = _pick_best_search_match(entries, duration)
    _cache_set(cache_key, best)
    return best


def write_lrc_file(audio_path: Path, lyrics: LyricsResult) -> Path | None:
    """
    Write a UTF-8 .lrc sidecar file next to *audio_path* atomically.
    Prefers synced lyrics over plain lyrics; returns None if no text is present.
    """
    if lyrics is None:
        return None

    text = lyrics.best_text
    if not text:
        return None

    lrc_path = Path(audio_path).with_suffix(".lrc")
    tmp_path: Path | None = None
    try:
        lrc_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=lrc_path.parent,
            prefix=f".{lrc_path.stem}_",
            suffix=".lrc.tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            tmp_fh.write(text + "\n")
        os.replace(tmp_path, lrc_path)
        return lrc_path
    except OSError as exc:
        logger.debug("Failed to write LRC file %s: %s", lrc_path, exc)
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return None
