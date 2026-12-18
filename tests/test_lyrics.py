"""Unit tests for lyrics.py — LyricsResult, cached LRCLIB fetching, fallback search, and atomic .lrc export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

import lyrics
from lyrics import LyricsResult, clear_lyrics_cache, fetch_lyrics, write_lrc_file


@pytest.fixture(autouse=True)
def reset_lyrics_cache() -> Any:
    """Clear the global lyrics LRU cache before and after every test."""
    clear_lyrics_cache()
    yield
    clear_lyrics_cache()


class FakeResponse:
    """Minimal mock of requests.Response for zero-network LRCLIB tests."""

    def __init__(
        self,
        status_code: int = 200,
        json_data: Any = None,
        json_error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


class FakeSession:
    """Configurable fake requests.Session recording every GET call."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        call = {
            "url": url,
            "params": dict(params or {}),
            "headers": dict(headers or {}),
            "timeout": timeout,
        }
        self.calls.append(call)
        result = self._handler(url, params or {}, len(self.calls))
        if isinstance(result, Exception):
            raise result
        return result


class TestLyricsResult:
    """Tests for LyricsResult.best_text and LyricsResult.has_lyrics."""

    def test_prefers_synced_over_plain_and_strips_whitespace(self) -> None:
        res = LyricsResult(
            plain="  Plain line 1\nPlain line 2  ",
            synced="  [00:10.00] Synced line 1\n[00:15.00] Synced line 2  \n",
        )
        assert res.best_text == "[00:10.00] Synced line 1\n[00:15.00] Synced line 2"
        assert res.has_lyrics is True

    def test_falls_back_to_plain_when_synced_empty_or_whitespace(self) -> None:
        res = LyricsResult(plain="  Just plain lyrics  ", synced="   \n\t  ")
        assert res.best_text == "Just plain lyrics"
        assert res.has_lyrics is True

    def test_empty_and_whitespace_only_have_no_lyrics(self) -> None:
        empty = LyricsResult()
        assert empty.best_text == ""
        assert empty.has_lyrics is False

        ws_only = LyricsResult(plain="   \n  ", synced="\t  ")
        assert ws_only.best_text == ""
        assert ws_only.has_lyrics is False


class TestFetchLyrics:
    """Zero-network tests for fetch_lyrics() with mocked requests.Session."""

    def test_exact_match_via_api_get_returns_synced_and_plain(self) -> None:
        def handler(url: str, params: dict[str, Any], _call_num: int) -> FakeResponse:
            assert url == lyrics._LRCLIB_GET_URL
            return FakeResponse(
                200,
                {
                    "plainLyrics": "  We're up all night to get lucky  ",
                    "syncedLyrics": "  [00:12.34] We're up all night to get lucky  ",
                    "instrumental": False,
                },
            )

        session = FakeSession(handler)
        track = {
            "name": "Get Lucky",
            "artists": "Daft Punk, Pharrell Williams",
            "album": "Random Access Memories",
            "duration_ms": 248_600,
        }

        result = fetch_lyrics(track, session=session, timeout=5.0)  # type: ignore[arg-type]
        assert result is not None
        assert result.plain == "We're up all night to get lucky"
        assert result.synced == "[00:12.34] We're up all night to get lucky"
        assert result.instrumental is False
        assert result.source == "lrclib"
        assert result.has_lyrics is True

        assert len(session.calls) == 1
        assert session.calls[0]["params"] == {
            "track_name": "Get Lucky",
            "artist_name": "Daft Punk",
            "album_name": "Random Access Memories",
            "duration": 249,
        }
        assert "Spodo" in session.calls[0]["headers"]["User-Agent"]

    def test_cache_hit_avoids_duplicate_request_and_clear_resets_cache(self) -> None:
        session = FakeSession(
            lambda _u, _p, _n: FakeResponse(
                200,
                {"plainLyrics": "Hello world", "syncedLyrics": "[00:01.00] Hello world"},
            )
        )
        track = {
            "name": "Hello",
            "artists": "Adele",
            "album": "25",
            "duration_ms": 295_000,
        }

        first = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        second = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert first is not None
        assert second == first
        assert len(session.calls) == 1

        clear_lyrics_cache()
        third = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert third == first
        assert len(session.calls) == 2

    def test_404_falls_back_to_search_and_picks_closest_synced_match(self) -> None:
        search_entries = [
            "malformed_entry",
            {
                "duration": 200,
                "plainLyrics": "",
                "syncedLyrics": "",
            },
            {
                "duration": 201,
                "plainLyrics": "Close plain only",
                "syncedLyrics": None,
            },
            {
                "duration": 204,
                "plainLyrics": "Close synced plain text",
                "syncedLyrics": "[00:05.00] Close synced match",
            },
            {
                "duration": 260,
                "plainLyrics": "Far synced plain text",
                "syncedLyrics": "[00:05.00] Far synced match",
            },
        ]

        def handler(url: str, _params: dict[str, Any], _n: int) -> FakeResponse:
            if url == lyrics._LRCLIB_GET_URL:
                return FakeResponse(404)
            assert url == lyrics._LRCLIB_SEARCH_URL
            return FakeResponse(200, search_entries)

        session = FakeSession(handler)
        track = {
            "name": "Blinding Lights",
            "artists": "The Weeknd",
            "album": "After Hours",
            "duration_ms": 200_000,
        }

        result = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert result is not None
        # Within 10s window, synced match (delta=4s) is preferred over plain-only (delta=1s)
        assert result.synced == "[00:05.00] Close synced match"
        assert len(session.calls) == 2
        assert session.calls[0]["url"] == lyrics._LRCLIB_GET_URL
        assert session.calls[1]["url"] == lyrics._LRCLIB_SEARCH_URL

    def test_search_fallback_prefers_within_window_over_far_synced(self) -> None:
        search_entries = [
            {
                "duration": 250,
                "plainLyrics": "Far synced",
                "syncedLyrics": "[00:10.00] Far synced",
            },
            {
                "duration": 182,
                "plainLyrics": "Close plain match",
                "syncedLyrics": None,
            },
        ]

        def handler(url: str, _params: dict[str, Any], _n: int) -> FakeResponse:
            if url == lyrics._LRCLIB_GET_URL:
                return FakeResponse(404)
            return FakeResponse(200, search_entries)

        session = FakeSession(handler)
        track = {"name": "Track X", "artists": "Artist X", "duration_ms": 180_000}

        result = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert result is not None
        assert result.plain == "Close plain match"
        assert result.synced == ""

    def test_instrumental_track_without_lyrics_returns_none(self) -> None:
        session = FakeSession(
            lambda _u, _p, _n: FakeResponse(
                200,
                {
                    "instrumental": True,
                    "plainLyrics": None,
                    "syncedLyrics": None,
                },
            )
        )
        track = {"name": "Orion", "artists": "Metallica", "duration_ms": 507_000}

        assert fetch_lyrics(track, session=session) is None  # type: ignore[arg-type]
        # Definitive 200 instrumental response is cached
        assert fetch_lyrics(track, session=session) is None  # type: ignore[arg-type]
        assert len(session.calls) == 1

    @pytest.mark.parametrize(
        "failure",
        [
            requests.Timeout("Connection timed out"),
            requests.ConnectionError("DNS resolution failed"),
            FakeResponse(503),
            FakeResponse(200, json_error=ValueError("Invalid JSON")),
            FakeResponse(200, json_data=["unexpected", "list"]),
        ],
    )
    def test_transient_errors_return_none_and_do_not_negatively_cache(
        self, failure: Any
    ) -> None:
        def handler(_url: str, _params: dict[str, Any], call_num: int) -> Any:
            if call_num == 1:
                return failure
            return FakeResponse(
                200,
                {"plainLyrics": "Recovered lyrics", "syncedLyrics": "[00:02.00] Recovered"},
            )

        session = FakeSession(handler)
        track = {"name": "Retry Song", "artists": "Retry Artist", "duration_ms": 180_000}

        first = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert first is None

        # Subsequent retry MUST hit the session again and succeed (no negative caching)
        second = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert second is not None
        assert second.synced == "[00:02.00] Recovered"
        assert len(session.calls) == 2

    def test_search_fallback_transient_error_not_negatively_cached(self) -> None:
        def handler(url: str, _params: dict[str, Any], call_num: int) -> Any:
            if url == lyrics._LRCLIB_GET_URL:
                return FakeResponse(404)
            if call_num == 2:
                return requests.Timeout("Search timed out")
            return FakeResponse(
                200,
                [{"duration": 180, "plainLyrics": "Found on retry", "syncedLyrics": ""}],
            )

        session = FakeSession(handler)
        track = {"name": "Fallback Retry", "artists": "Artist", "duration_ms": 180_000}

        assert fetch_lyrics(track, session=session) is None  # type: ignore[arg-type]
        recovered = fetch_lyrics(track, session=session)  # type: ignore[arg-type]
        assert recovered is not None
        assert recovered.plain == "Found on retry"
        assert len(session.calls) == 4

    def test_missing_track_or_artist_skips_network(self) -> None:
        session = FakeSession(lambda _u, _p, _n: FakeResponse(200, {}))
        assert fetch_lyrics({}, session=session) is None  # type: ignore[arg-type]
        assert fetch_lyrics({"name": "Only Title"}, session=session) is None  # type: ignore[arg-type]
        assert fetch_lyrics({"artists": "Only Artist"}, session=session) is None  # type: ignore[arg-type]
        assert fetch_lyrics("not-a-dict", session=session) is None  # type: ignore[arg-type]
        assert session.calls == []


class TestWriteLrcFile:
    """Tests for write_lrc_file() atomic UTF-8 .lrc sidecar export."""

    def test_writes_utf8_lrc_preferring_synced_and_leaves_no_tmp(self, tmp_path: Path) -> None:
        audio_path = tmp_path / "Björk - Jóga.flac"
        res = LyricsResult(
            plain="Plain fallback",
            synced="[00:12.00] All these accidents\n[00:16.50] That happen — 日本語",
        )

        lrc_path = write_lrc_file(audio_path, res)
        assert lrc_path == tmp_path / "Björk - Jóga.lrc"
        assert lrc_path.is_file()
        assert lrc_path.read_text(encoding="utf-8") == (
            "[00:12.00] All these accidents\n[00:16.50] That happen — 日本語\n"
        )
        assert list(tmp_path.glob("*.tmp")) == []

    def test_falls_back_to_plain_when_synced_is_empty(self, tmp_path: Path) -> None:
        audio_path = tmp_path / "Song.mp3"
        res = LyricsResult(plain="Line one\nLine two", synced="   ")

        lrc_path = write_lrc_file(audio_path, res)
        assert lrc_path == tmp_path / "Song.lrc"
        assert lrc_path.read_text(encoding="utf-8") == "Line one\nLine two\n"
        assert list(tmp_path.glob("*.tmp")) == []

    def test_returns_none_when_empty_or_none(self, tmp_path: Path) -> None:
        audio_path = tmp_path / "Empty.mp3"
        assert write_lrc_file(audio_path, LyricsResult()) is None
        assert write_lrc_file(audio_path, LyricsResult(plain="  ", synced=" ")) is None
        assert write_lrc_file(audio_path, None) is None  # type: ignore[arg-type]
        assert not audio_path.with_suffix(".lrc").exists()
        assert list(tmp_path.glob("*.tmp")) == []
