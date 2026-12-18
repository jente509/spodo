"""Unit tests for downloader.py — sanitization, scoring, cookie security, M3U8, and download engine."""

from __future__ import annotations

import http.cookiejar
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mutagen.id3 import APIC, ID3, USLT
from yt_dlp.utils import DownloadCancelled

import downloader
from downloader import (
    _YTDLP_CODEC_MAP,
    Downloader,
    _apply_id3_tags,
    _apply_vorbis_fields,
    _clean_ansi,
    _detect_image_mime,
    _extract_bitrate_number,
    _filter_youtube_cookies,
    _generate_candidate_queries,
    _parse_speed_limit_bytes,
    _sanitize_filename,
    _score_youtube_candidate,
    _tag_m4a,
    find_existing_track_indices,
    get_track_expected_path,
    inspect_audio_file,
    is_track_upgradeable,
    render_filename_template,
    resolve_cookie_opts,
    scan_local_tracks,
    write_m3u8_playlist,
)
from lyrics import LyricsResult


def _make_cookie(domain: str, name: str = "SID", value: str = "secret") -> http.cookiejar.Cookie:
    """Create a minimal http.cookiejar.Cookie for domain-filtering tests."""
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=False,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


@pytest.fixture(autouse=True)
def isolate_downloader_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate cookie and FFmpeg paths into tmp_path so tests never touch ~/.spodo."""
    cfg_dir = tmp_path / "spodo_dl_cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(downloader, "FFMPEG_DIR", cfg_dir / "ffmpeg")
    monkeypatch.setattr(downloader, "SAVED_COOKIES_FILE", cfg_dir / "youtube_cookies.txt")
    monkeypatch.setattr(downloader, "SAVED_COOKIES_META_FILE", cfg_dir / "youtube_cookies.meta.json")
    monkeypatch.setattr(downloader.lyrics, "fetch_lyrics", lambda *args, **kwargs: None)
    return cfg_dir


class TestPureDownloaderHelpers:
    """Tests for filename sanitization, ANSI stripping, bitrate parsing, MIME sniffing, and queries."""

    def test_sanitize_filename_invalid_chars_and_empty(self) -> None:
        assert _sanitize_filename('A<B>C:D"E/F\\G|H?I*J\x01\x1f') == "ABCDEFGHIJ"
        assert _sanitize_filename("") == "unknown"
        assert _sanitize_filename("   ...   ") == "unknown"
        assert _sanitize_filename('<>:"/\\|?*') == "unknown"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("CON", "_CON"),
            ("NUL", "_NUL"),
            ("COM1", "_COM1"),
            ("CON.txt", "_CON.txt"),
            ("nul.mp3", "_nul.mp3"),
            ("LPT9.flac", "_LPT9.flac"),
        ],
    )
    def test_sanitize_filename_windows_reserved_names(self, raw: str, expected: str) -> None:
        assert _sanitize_filename(raw) == expected

    def test_sanitize_filename_strips_trailing_dots_and_spaces_after_truncation(self) -> None:
        # Characters 138..142 are dots/spaces right across the 140-char truncation boundary
        raw = ("a" * 137) + "...   extra_suffix_beyond_140"
        sanitized = _sanitize_filename(raw)
        assert len(sanitized) <= 140
        assert not sanitized.endswith((".", " "))
        assert sanitized == "a" * 137

    def test_clean_ansi(self) -> None:
        assert _clean_ansi("") == ""
        assert _clean_ansi("\x1b[0;94m 50.0%\x1b[0m") == " 50.0%"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("320k", "320"),
            ("320K", "320"),
            ("192kbps", "192"),
            ("128", "128"),
            ("bad", "320"),
            ("", "320"),
        ],
    )
    def test_extract_bitrate_number(self, raw: str, expected: str) -> None:
        assert _extract_bitrate_number(raw) == expected

    def test_detect_image_mime(self) -> None:
        assert _detect_image_mime(b"\x89PNG\r\n\x1a\n\x00\x00") == "image/png"
        assert _detect_image_mime(b"\xff\xd8\xff\xe0\x00\x10") == "image/jpeg"
        assert _detect_image_mime(b"RIFF\x12\x34\x56\x78WEBP\x00\x00") == "image/webp"
        assert _detect_image_mime(b"GIF89a\x01\x00") == "image/gif"
        assert _detect_image_mime(b"unknown_bytes") == "image/jpeg"
        assert _detect_image_mime(b"") == "image/jpeg"
        assert _detect_image_mime(None) == "image/jpeg"

    def test_generate_candidate_queries(self) -> None:
        queries = _generate_candidate_queries(
            "Daft Punk",
            "Get Lucky (feat. Pharrell Williams) - Remastered 2021",
            isrc="USQX91300108",
        )
        assert queries[0] == "ytsearch5:USQX91300108"
        # No duplicates
        assert len(queries) == len(set(queries))
        # Stripped variant is included alongside original
        assert any("Daft Punk - Get Lucky audio" in q for q in queries)
        assert any("Get Lucky (feat. Pharrell Williams)" in q for q in queries)


class TestFilenameTemplates:
    """Tests for render_filename_template() presets, fallback behavior, and sanitization."""

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("{artists} - {title}", "Daft Punk, Pharrell Williams - Get Lucky"),
            ("{track_number:02d} - {title}", "08 - Get Lucky"),
            (
                "{track_number:02d} - {artists} - {title}",
                "08 - Daft Punk, Pharrell Williams - Get Lucky",
            ),
            ("{title} - {artists}", "Get Lucky - Daft Punk, Pharrell Williams"),
            (
                "{album} - {track_number:02d} - {title}",
                "Random Access Memories - 08 - Get Lucky",
            ),
            ("{year} - {album_artist} - {title}", "2013 - Daft Punk - Get Lucky"),
        ],
    )
    def test_render_filename_template_presets(self, template: str, expected: str) -> None:
        track = {
            "name": "Get Lucky",
            "artists": "Daft Punk, Pharrell Williams",
            "album": "Random Access Memories",
            "album_artist": "Daft Punk",
            "track_number": 8,
            "disc_number": 1,
            "release_date": "2013-05-17",
        }
        assert render_filename_template(track, template) == expected

    @pytest.mark.parametrize(
        "bad_template",
        [
            "{unknown_field} - {title}",
            "{artists - {title}",
            "{track_number:invalid_spec}",
            "",
            "   ",
            None,
        ],
    )
    def test_render_filename_template_invalid_falls_back_cleanly(
        self, bad_template: object
    ) -> None:
        track = {"name": "Song Title", "artists": "Cool Artist", "track_number": 3}
        assert render_filename_template(track, bad_template) == "Cool Artist - Song Title"  # type: ignore[arg-type]

    def test_render_filename_template_sanitizes_output(self) -> None:
        track = {
            "name": 'What?: A/B*C "Live"',
            "artists": "AC/DC",
            "album": "Back: In Black",
            "track_number": 1,
        }
        rendered = render_filename_template(track, "{artists} - {title}")
        assert rendered == "ACDC - What ABC Live"

        reserved_track = {"name": "CON", "artists": "Artist"}
        assert render_filename_template(reserved_track, "{title}") == "_CON"


class TestYouTubeCandidateScoring:
    """Tests for _score_youtube_candidate()."""

    def test_prefers_duration_match_and_topic_channel_over_variants(self) -> None:
        track = {
            "name": "Blinding Lights",
            "artists": "The Weeknd",
            "album": "After Hours",
            "duration_ms": 200_000,
        }
        topic_match = {
            "title": "Blinding Lights",
            "channel": "The Weeknd - Topic",
            "description": "Provided to YouTube by Republic Records",
            "duration": 201,
        }
        live_cover = {
            "title": "Blinding Lights (Live Acoustic Cover)",
            "channel": "Random Fan Channel",
            "duration": 265,
        }
        remix_wrong_dur = {
            "title": "Blinding Lights (Club Remix Slowed)",
            "channel": "DJ Random",
            "duration": 310,
        }

        score_topic = _score_youtube_candidate(topic_match, track)
        score_live = _score_youtube_candidate(live_cover, track)
        score_remix = _score_youtube_candidate(remix_wrong_dur, track)

        assert score_topic > score_live
        assert score_topic > score_remix

    def test_does_not_penalize_remix_or_live_when_in_spotify_title(self) -> None:
        remix_track = {
            "name": "Titanium (Club Remix)",
            "artists": "David Guetta",
            "album": "Nothing but the Beat",
            "duration_ms": 240_000,
        }
        base_entry = {
            "title": "Titanium",
            "channel": "David Guetta - Topic",
            "duration": 240,
        }
        remix_entry = {
            "title": "Titanium (Club Remix)",
            "channel": "David Guetta - Topic",
            "duration": 240,
        }
        # Matching title with "Remix" should score >= base entry (no -35 penalty)
        assert _score_youtube_candidate(remix_entry, remix_track) >= _score_youtube_candidate(
            base_entry, remix_track
        )

        live_track = {
            "name": "Hotel California (Live)",
            "artists": "Eagles",
            "album": "Hell Freezes Over",
            "duration_ms": 420_000,
        }
        live_entry = {
            "title": "Hotel California (Live)",
            "channel": "Eagles - Topic",
            "duration": 420,
        }
        # If penalized by -35, score would drop significantly below expected positive range
        score_live_wanted = _score_youtube_candidate(live_entry, live_track)
        studio_track = {**live_track, "name": "Hotel California"}
        score_live_unwanted = _score_youtube_candidate(live_entry, studio_track)
        assert score_live_wanted > score_live_unwanted + 30.0

    def test_rejects_active_live_streams(self) -> None:
        track = {"name": "Song", "artists": "Artist", "duration_ms": 180_000}
        assert _score_youtube_candidate({"title": "Song", "is_live": True}, track) == -1000.0
        assert (
            _score_youtube_candidate({"title": "Song", "live_status": "is_upcoming"}, track)
            == -1000.0
        )


class TestCookieSecurityAndResolution:
    """Critical security tests for YouTube-only cookie filtering and resolve_cookie_opts()."""

    def test_filter_youtube_cookies_strips_non_youtube_domains(self) -> None:
        jar = http.cookiejar.CookieJar()
        allowed_domains = [
            ".youtube.com",
            "music.youtube.com",
            ".google.com",
            ".googlevideo.com",
            ".youtu.be",
        ]
        blocked_domains = [
            "github.com",
            "chase.com",
            "mail.example.com",
            "evil-youtube.com",
            "youtube.com.attacker.org",
            ".notgoogle.com",
        ]
        for dom in allowed_domains + blocked_domains:
            jar.set_cookie(_make_cookie(dom, name=f"c_{dom}"))

        filtered = _filter_youtube_cookies(jar)
        kept_domains = {c.domain for c in filtered}

        assert kept_domains == set(allowed_domains)
        for blocked in blocked_domains:
            assert blocked not in kept_domains

    def test_resolve_cookie_opts_none_and_file_validation(self, tmp_path: Path) -> None:
        assert resolve_cookie_opts("none") == {}
        assert resolve_cookie_opts("") == {}

        # File mode must reject directories (only is_file() allowed)
        a_dir = tmp_path / "cookie_dir"
        a_dir.mkdir()
        assert resolve_cookie_opts("file", str(a_dir)) == {}
        assert resolve_cookie_opts("file", str(tmp_path / "missing.txt")) == {}

        valid_file = tmp_path / "cookies.txt"
        valid_file.write_text(".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n", encoding="utf-8")
        assert resolve_cookie_opts("file", str(valid_file)) == {"cookiefile": str(valid_file)}

    def test_resolve_cookie_opts_browser_meta_match_and_no_dpapi_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        downloader.SAVED_COOKIES_FILE.write_text(
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n", encoding="utf-8"
        )
        downloader.SAVED_COOKIES_META_FILE.write_text(
            json.dumps({"browser": "chrome"}), encoding="utf-8"
        )

        sync_calls: list[str] = []

        def fake_sync_fail(browser: str) -> tuple[bool, str, int]:
            sync_calls.append(browser)
            return False, "DPAPI locked", 0

        monkeypatch.setattr(downloader, "sync_browser_cookies", fake_sync_fail)

        # Matching browser reuses cached file without re-syncing
        assert resolve_cookie_opts("chrome") == {
            "cookiefile": str(downloader.SAVED_COOKIES_FILE)
        }
        assert sync_calls == []

        # Switching to firefox MUST NOT reuse stale chrome cookies, and MUST NOT fall back to cookiesfrombrowser
        opts = resolve_cookie_opts("firefox")
        assert sync_calls == ["firefox"]
        assert opts == {}
        assert "cookiesfrombrowser" not in opts


class TestM3u8Export:
    """Tests for write_m3u8_playlist()."""

    def test_writes_valid_utf8_m3u8_with_relative_filenames(self, tmp_path: Path) -> None:
        entries = [
            (
                {"artists": "Björk", "name": "Jóga", "duration_ms": 305_000},
                tmp_path / "Björk - Jóga.mp3",
            ),
            (
                {"artists": "Daft Punk", "name": "One More Time", "duration_ms": 320_000},
                "Daft Punk - One More Time.mp3",
            ),
        ]
        m3u8_path = write_m3u8_playlist(tmp_path, "Café Mix", entries)
        assert m3u8_path is not None
        assert m3u8_path.is_file()
        assert m3u8_path.name == "Café Mix.m3u8"

        content = m3u8_path.read_text(encoding="utf-8").splitlines()
        assert content == [
            "#EXTM3U",
            "#EXTINF:305,Björk - Jóga",
            "Björk - Jóga.mp3",
            "#EXTINF:320,Daft Punk - One More Time",
            "Daft Punk - One More Time.mp3",
        ]

    def test_returns_none_for_empty_entries(self, tmp_path: Path) -> None:
        assert write_m3u8_playlist(tmp_path, "Empty", []) is None


class TestDownloaderEngine:
    """Tests for Downloader codec map, deduplication, skip logic, cancellation, and aborts."""

    def test_ogg_codec_maps_to_vorbis(self) -> None:
        assert _YTDLP_CODEC_MAP["ogg"] == "vorbis"
        for fmt in ("mp3", "flac", "ogg", "opus", "m4a", "wav"):
            assert fmt in _YTDLP_CODEC_MAP

    def test_deduplication_and_unique_filename_preallocation(self) -> None:
        tracks = [
            {"id": "id1", "artists": "Artist", "name": "Song"},
            {"id": "id1", "artists": "Artist", "name": "Song"},  # Duplicate ID skipped
            {"id": "id2", "artists": "Artist", "name": "Song"},  # Same filename -> (2)
            {"id": "id3", "artists": "artist", "name": "song"},  # Case collision -> (3)
        ]
        items = Downloader._prepare_work_items(tracks)
        assert len(items) == 3
        assert [item[0] for item in items] == [0, 2, 3]
        assert [item[2] for item in items] == [
            "Artist - Song",
            "Artist - Song (2)",
            "artist - song (3)",
        ]

    def test_download_tracks_skip_existing_redownload_tiny_callbacks_and_m3u8(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "ensure_ffmpeg", lambda on_log=None: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *args, **kwargs: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *args, **kwargs: None)

        playlist_dir = tmp_path / "My Playlist"
        playlist_dir.mkdir()

        # Pre-existing valid file (> 1024 bytes) -> should be skipped
        existing_good = playlist_dir / "Artist A - Existing Track.mp3"
        existing_good.write_bytes(b"\x00" * 2048)

        # Tiny corrupt file (100 bytes <= 1024 bytes) -> MUST be re-downloaded
        existing_tiny = playlist_dir / "Artist B - Tiny Corrupt.mp3"
        existing_tiny.write_bytes(b"\x00" * 100)

        downloaded_targets: list[str] = []

        class FakeYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> FakeYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid123", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                out_file = out_dir / f"{stem}.mp3"
                out_file.write_bytes(b"ID3" + b"\x00" * 4096)
                downloaded_targets.append(stem)

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", FakeYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        progress_events: list[tuple[int, int, int]] = []
        complete_events: list[tuple[int, int, int]] = []

        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=True,
        )
        tracks = [
            {"id": "t1", "artists": "Artist A", "name": "Existing Track", "duration_ms": 180_000},
            {"id": "t2", "artists": "Artist B", "name": "Tiny Corrupt", "duration_ms": 200_000},
            {"id": "t3", "artists": "Artist C", "name": "Fresh Song", "duration_ms": 210_000},
        ]
        dl.download_tracks(
            tracks,
            folder_name="My Playlist",
            on_track_status=lambda i, s, d: statuses.append((i, s, d)),
            on_progress=lambda c, f, tot: progress_events.append((c, f, tot)),
            on_complete=lambda c, f, tot: complete_events.append((c, f, tot)),
        )

        # Track 0 was skipped (not sent to yt-dlp), tracks 1 & 2 were downloaded
        assert downloaded_targets == ["Artist B - Tiny Corrupt", "Artist C - Fresh Song"]
        assert existing_tiny.stat().st_size > 1024
        assert (0, "skipped", "Artist A - Existing Track.mp3") in statuses
        assert (1, "done", "Artist B - Tiny Corrupt.mp3") in statuses
        assert (2, "done", "Artist C - Fresh Song.mp3") in statuses
        assert progress_events == [(1, 0, 3), (2, 0, 3), (3, 0, 3)]
        assert complete_events == [(3, 0, 3)]
        assert dl.last_skipped_count == 1
        assert dl.failed_tracks == []

        # M3U8 playlist exported with all 3 tracks in order
        m3u8 = playlist_dir / "My Playlist.m3u8"
        assert m3u8.is_file()
        m3u8_text = m3u8.read_text(encoding="utf-8")
        assert "#EXTM3U" in m3u8_text
        assert "Artist A - Existing Track.mp3" in m3u8_text
        assert "Artist B - Tiny Corrupt.mp3" in m3u8_text
        assert "Artist C - Fresh Song.mp3" in m3u8_text

    def test_cancellation_cleans_bracketed_temp_files_and_does_not_mark_failed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "ensure_ffmpeg", lambda on_log=None: str(tmp_path / "ffmpeg.exe"))

        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
        )

        class CancellingYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> CancellingYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                # Create .part and .ytdl files with [Remix] brackets in filename
                (out_dir / f"{stem}.webm.part").write_bytes(b"partial")
                (out_dir / f"{stem}.webm.ytdl").write_text("meta", encoding="utf-8")
                dl.cancel()
                raise DownloadCancelled("Cancelled by user")

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", CancellingYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        complete_events: list[tuple[int, int, int]] = []

        tracks = [
            {"id": "r1", "artists": "DJ Test", "name": "Track [Remix]"},
            {"id": "r2", "artists": "DJ Test", "name": "Second Song"},
        ]
        dl.download_tracks(
            tracks,
            on_track_status=lambda i, s, d: statuses.append((i, s, d)),
            on_complete=lambda c, f, tot: complete_events.append((c, f, tot)),
        )

        # Cancelled tracks are marked cancelled, never failed
        assert (0, "cancelled", "") in statuses
        assert not any(s == "failed" for _, s, _ in statuses)
        assert dl.failed_tracks == []
        assert complete_events == [(0, 0, 2)]

        # Leftover .part and .ytdl files with [Remix] glob metacharacters were cleaned up
        assert list(tmp_path.glob("*.part")) == []
        assert list(tmp_path.glob("*.ytdl")) == []

    def test_empty_music_dir_aborts_cleanly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: "ffmpeg.exe")
        logs: list[str] = []
        complete_events: list[tuple[int, int, int]] = []

        dl = Downloader(music_dir="   ", concurrent_workers=1)
        tracks = [{"id": "t1", "artists": "A", "name": "B"}]
        dl.download_tracks(
            tracks,
            on_log=logs.append,
            on_complete=lambda c, f, tot: complete_events.append((c, f, tot)),
        )

        assert complete_events == [(0, 1, 1)]
        assert any("No download folder" in m for m in logs)

    def test_missing_ffmpeg_aborts_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: None)
        monkeypatch.setattr(downloader, "ensure_ffmpeg", lambda on_log=None: None)
        logs: list[str] = []
        complete_events: list[tuple[int, int, int]] = []

        dl = Downloader(music_dir=str(tmp_path), concurrent_workers=1)
        tracks = [{"id": "t1", "artists": "A", "name": "B"}]
        dl.download_tracks(
            tracks,
            on_log=logs.append,
            on_complete=lambda c, f, tot: complete_events.append((c, f, tot)),
        )

        assert complete_events == [(0, 1, 1)]
        assert any("FFmpeg is required" in m for m in logs)


class TestDownloaderV2Features:
    """Tests for v2.0 features: create_subfolder, skip_existing, lyrics tagging, and .lrc export."""

    @staticmethod
    def _make_fake_ydl_cls(
        ext: str = "mp3",
        recorded_stems: list[str] | None = None,
    ) -> type:
        class FakeYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> FakeYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                out_file = out_dir / f"{stem}.{ext}"
                out_file.write_bytes(b"ID3" + b"\x00" * 4096)
                if recorded_stems is not None:
                    recorded_stems.append(stem)

        return FakeYoutubeDL

    def test_create_subfolder_false_saves_directly_in_music_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)
        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", self._make_fake_ydl_cls("mp3"))

        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
        )
        tracks = [{"id": "t1", "artists": "Daft Punk", "name": "Voyager", "duration_ms": 227_000}]
        dl.download_tracks(tracks, folder_name="Discovery Playlist")

        assert dl.last_output_dir == tmp_path
        assert (tmp_path / "Daft Punk - Voyager.mp3").is_file()
        assert not (tmp_path / "Discovery Playlist").exists()

    def test_skip_existing_false_redownloads_large_existing_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        downloaded_stems: list[str] = []
        monkeypatch.setattr(
            downloader.yt_dlp,
            "YoutubeDL",
            self._make_fake_ydl_cls("mp3", recorded_stems=downloaded_stems),
        )

        existing = tmp_path / "Artist - Existing.mp3"
        existing.write_bytes(b"\x11" * 2048)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            skip_existing=False,
            embed_lyrics=False,
        )
        tracks = [{"id": "t1", "artists": "Artist", "name": "Existing", "duration_ms": 180_000}]
        dl.download_tracks(
            tracks,
            on_track_status=lambda i, s, d: statuses.append((i, s, d)),
        )

        assert downloaded_stems == ["Artist - Existing"]
        assert (0, "done", "Artist - Existing.mp3") in statuses
        assert dl.last_skipped_count == 0
        # File was overwritten with fresh content from FakeYoutubeDL
        assert existing.read_bytes().startswith(b"ID3")

    def test_apply_id3_tags_embeds_and_replaces_uslt_lyrics(self) -> None:
        tags = ID3()
        track = {
            "name": "Get Lucky",
            "artists": "Daft Punk",
            "album": "Random Access Memories",
            "track_number": 8,
            "total_tracks": 13,
            "release_date": "2013-05-17",
            "isrc": "USQX91300108",
        }

        _apply_id3_tags(tags, track, art_data=None, lyrics_text="First lyrics")
        uslt_frames = tags.getall("USLT")
        assert len(uslt_frames) == 1
        assert uslt_frames[0].text == "First lyrics"
        assert uslt_frames[0].lang == "eng"

        # Calling again replaces USLT without duplicating
        _apply_id3_tags(tags, track, art_data=None, lyrics_text="Updated lyrics")
        uslt_frames = tags.getall("USLT")
        assert len(uslt_frames) == 1
        assert uslt_frames[0].text == "Updated lyrics"

        # Empty lyrics_text does not add USLT
        empty_tags = ID3()
        _apply_id3_tags(empty_tags, track, art_data=None, lyrics_text="")
        assert empty_tags.getall("USLT") == []

    def test_apply_vorbis_fields_embeds_lyrics_tag(self) -> None:
        track = {
            "name": "Jóga",
            "artists": "Björk",
            "album": "Homogenic",
            "track_number": 2,
        }
        vorbis_audio: dict[str, str] = {}
        _apply_vorbis_fields(vorbis_audio, track, lyrics_text="All these accidents")
        assert vorbis_audio["LYRICS"] == "All these accidents"
        assert vorbis_audio["TITLE"] == "Jóga"

        vorbis_no_lyrics: dict[str, str] = {}
        _apply_vorbis_fields(vorbis_no_lyrics, track, lyrics_text="")
        assert "LYRICS" not in vorbis_no_lyrics

    def test_tag_m4a_embeds_lyr_atom(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class FakeMP4(dict):
            def __init__(self, _path: Path) -> None:
                super().__init__()
                self.saved = False

            def save(self) -> None:
                self.saved = True

        created_instances: list[FakeMP4] = []

        def fake_mp4_ctor(path: Path) -> FakeMP4:
            inst = FakeMP4(path)
            created_instances.append(inst)
            return inst

        monkeypatch.setattr(downloader, "MP4", fake_mp4_ctor)

        track = {
            "name": "Starboy",
            "artists": "The Weeknd",
            "album": "Starboy",
            "track_number": 1,
            "total_tracks": 18,
        }
        _tag_m4a(tmp_path / "starboy.m4a", track, art_data=None, lyrics_text="I'm tryna put you")
        assert len(created_instances) == 1
        assert created_instances[0]["\xa9lyr"] == ["I'm tryna put you"]
        assert created_instances[0].saved is True

        _tag_m4a(tmp_path / "starboy2.m4a", track, art_data=None, lyrics_text="")
        assert "\xa9lyr" not in created_instances[1]

    def test_save_lrc_and_embed_lyrics_during_download(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", self._make_fake_ydl_cls("mp3"))

        mocked_result = LyricsResult(
            plain="Plain verse line",
            synced="[00:04.20] Synced verse line",
        )
        monkeypatch.setattr(
            downloader.lyrics,
            "fetch_lyrics",
            lambda track, session=None, timeout=4.0: mocked_result,
        )

        tag_calls: list[dict[str, Any]] = []

        def fake_tag_file(
            filepath: Path,
            track: dict,
            fmt: str,
            art_data: bytes | None,
            lyrics_text: str = "",
        ) -> None:
            tag_calls.append({"filepath": filepath, "fmt": fmt, "lyrics_text": lyrics_text})

        monkeypatch.setattr(downloader, "_tag_file", fake_tag_file)

        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=True,
            save_lrc=True,
        )
        tracks = [{"id": "l1", "artists": "Artist", "name": "Lyric Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks)

        lrc_file = tmp_path / "Artist - Lyric Song.lrc"
        assert lrc_file.is_file()
        assert lrc_file.read_text(encoding="utf-8") == "[00:04.20] Synced verse line\n"
        assert len(tag_calls) == 1
        assert tag_calls[0]["lyrics_text"] == "Plain verse line"

        # When embed_lyrics=False and save_lrc=True: .lrc is written, embedded tag receives ""
        tag_calls.clear()
        dl_lrc_only = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            skip_existing=False,
            embed_lyrics=False,
            save_lrc=True,
        )
        dl_lrc_only.download_tracks(tracks)
        assert lrc_file.is_file()
        assert len(tag_calls) == 1
        assert tag_calls[0]["lyrics_text"] == ""


class TestDownloaderV21Features:
    """Tests for v2.1 features: speed limit parsing, path prediction, local scan, and loudnorm/ratelimit opts."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("unlimited", None),
            ("UNLIMITED", None),
            ("", None),
            ("   ", None),
            ("1M", 1 * 1024 * 1024),
            ("2M", 2 * 1024 * 1024),
            ("5M", 5 * 1024 * 1024),
            ("10M", 10 * 1024 * 1024),
            ("500K", 500 * 1024),
            ("500k", 500 * 1024),
            (" 2.5M ", int(2.5 * 1024 * 1024)),
            ("0M", None),
            ("-2M", None),
            ("invalid", None),
            ("99X", None),
            (None, None),
        ],
    )
    def test_parse_speed_limit_bytes(self, raw: object, expected: int | None) -> None:
        assert _parse_speed_limit_bytes(raw) == expected  # type: ignore[arg-type]

    def test_get_track_expected_path(self, tmp_path: Path) -> None:
        track = {
            "name": "Get Lucky",
            "artists": "Daft Punk",
            "album": "Random Access Memories",
            "track_number": 8,
        }

        # With create_subfolder=True and sanitized folder name
        with_sub = get_track_expected_path(
            track,
            str(tmp_path),
            folder_name='My: Favorite/Mix*?',
            output_format="mp3",
            create_subfolder=True,
        )
        assert with_sub == tmp_path / "My FavoriteMix" / "Daft Punk - Get Lucky.mp3"

        # With create_subfolder=False (ignores folder_name)
        without_sub = get_track_expected_path(
            track,
            str(tmp_path),
            folder_name="My FavoriteMix",
            output_format=".FLAC",
            create_subfolder=False,
        )
        assert without_sub == tmp_path / "Daft Punk - Get Lucky.flac"

        # With custom filename_template and Windows reserved folder name
        custom = get_track_expected_path(
            track,
            str(tmp_path),
            folder_name="CON",
            output_format="opus",
            filename_template="{track_number:02d} - {title}",
            create_subfolder=True,
        )
        assert custom == tmp_path / "_CON" / "08 - Get Lucky.opus"

    def test_find_existing_track_indices_valid_tiny_duplicates_and_collisions(
        self, tmp_path: Path
    ) -> None:
        playlist_dir = tmp_path / "Summer Mix"
        playlist_dir.mkdir()

        # Valid (> 1024 bytes) files
        (playlist_dir / "Artist - Track One.mp3").write_bytes(b"\x00" * 1025)
        (playlist_dir / "Artist - Collide.mp3").write_bytes(b"\x00" * 2048)
        (playlist_dir / "Artist - Collide (2).mp3").write_bytes(b"\x00" * 2048)

        # Tiny / corrupt (<= 1024 bytes) files — must NOT be treated as existing
        (playlist_dir / "Artist - Exact Boundary.mp3").write_bytes(b"\x00" * 1024)
        (playlist_dir / "Artist - Empty File.mp3").write_bytes(b"")

        tracks = [
            {"id": "id1", "artists": "Artist", "name": "Track One"},        # 0: exists
            {"id": "id1", "artists": "Artist", "name": "Track One"},        # 1: dup ID of existing -> exists
            {"id": "id2", "artists": "Artist", "name": "Exact Boundary"},   # 2: == 1024 bytes -> ignored
            {"id": "id2", "artists": "Artist", "name": "Exact Boundary"},   # 3: dup ID of tiny -> ignored
            {"id": "id3", "artists": "Artist", "name": "Empty File"},       # 4: 0 bytes -> ignored
            {"id": "id4", "artists": "Artist", "name": "Collide"},          # 5: Collide.mp3 -> exists
            {"id": "id5", "artists": "Artist", "name": "Collide"},          # 6: Collide (2).mp3 -> exists
            {"id": "id6", "artists": "Artist", "name": "Collide"},          # 7: Collide (3).mp3 -> missing
            {"id": "id7", "artists": "Artist", "name": "Not Downloaded"},   # 8: missing
        ]

        found = find_existing_track_indices(
            tracks,
            str(tmp_path),
            folder_name="Summer Mix",
            output_format="mp3",
            create_subfolder=True,
        )
        assert found == {0, 1, 5, 6}

    def test_find_existing_track_indices_empty_or_missing_dir(self, tmp_path: Path) -> None:
        tracks = [{"id": "id1", "artists": "Artist", "name": "Song"}]

        # Empty music_dir
        assert find_existing_track_indices(tracks, "") == set()
        assert find_existing_track_indices(tracks, "   ") == set()

        # Empty track list
        assert find_existing_track_indices([], str(tmp_path)) == set()

        # Non-existent target directory
        assert (
            find_existing_track_indices(
                tracks,
                str(tmp_path),
                folder_name="Does Not Exist",
                create_subfolder=True,
            )
            == set()
        )

    def test_downloader_normalize_audio_and_speed_limit_ydl_opts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        captured_download_opts: list[dict[str, Any]] = []

        class CapturingYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> CapturingYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                captured_download_opts.append(dict(self.opts))
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                (out_dir / f"{stem}.mp3").write_bytes(b"ID3" + b"\x00" * 4096)

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", CapturingYoutubeDL)

        track = [{"id": "n1", "artists": "Artist", "name": "Loudnorm Song", "duration_ms": 180_000}]

        # Case 1: normalize_audio=True and speed_limit="2M"
        dl_enabled = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            skip_existing=False,
            embed_lyrics=False,
            normalize_audio=True,
            speed_limit="2M",
        )
        dl_enabled.download_tracks(track)

        assert len(captured_download_opts) == 1
        enabled_opts = captured_download_opts[0]
        assert enabled_opts["postprocessor_args"] == {
            "extractaudio": ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
        }
        assert enabled_opts["ratelimit"] == 2 * 1024 * 1024

        # Case 2: normalize_audio=False and speed_limit="unlimited"
        captured_download_opts.clear()
        dl_disabled = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            skip_existing=False,
            embed_lyrics=False,
            normalize_audio=False,
            speed_limit="unlimited",
        )
        dl_disabled.download_tracks(track)

        assert len(captured_download_opts) == 1
        disabled_opts = captured_download_opts[0]
        assert "postprocessor_args" not in disabled_opts
        assert "ratelimit" not in disabled_opts


class TestTrackInspectionAndAtomicUpgrade:
    """Tests for cross-format audio inspection, upgrade eligibility, local scanning, and atomic upgrades."""

    @pytest.mark.parametrize(
        ("fmt", "raw_bitrate", "sample_rate", "expected_kbps", "expected_lossless"),
        [
            ("mp3", 128_000, 44100, 128, False),
            ("flac", 950_000, 44100, 950, True),
            ("ogg", 192_000, 48000, 192, False),
            ("opus", 0, 48000, 0, False),
            ("m4a", 256_000, 44100, 256, False),
            ("wav", 1_411_200, 44100, 1411, True),
        ],
    )
    def test_inspect_audio_file_all_six_formats(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fmt: str,
        raw_bitrate: int,
        sample_rate: int,
        expected_kbps: int,
        expected_lossless: bool,
    ) -> None:
        audio_path = tmp_path / f"sample.{fmt}"
        audio_path.write_bytes(b"\x00" * 4096)

        if fmt in ("mp3", "wav"):
            tags = ID3()
            tags.add(USLT(encoding=3, lang="eng", desc="", text="Some synced lyrics"))
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=b"\xff\xd8\xff"))
            fake_audio = SimpleNamespace(
                info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
                tags=tags,
            )
        elif fmt == "flac":
            fake_audio = SimpleNamespace(
                info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
                tags={"LYRICS": ["FLAC lyrics line"]},
                pictures=[object()],
            )
        elif fmt == "ogg":
            fake_audio = SimpleNamespace(
                info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
                tags={"LYRICS": ["Ogg verse"], "METADATA_BLOCK_PICTURE": ["encoded_pic"]},
            )
        elif fmt == "opus":
            fake_audio = SimpleNamespace(
                info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
                tags={"lyrics": ["Opus verse"], "metadata_block_picture": ["encoded_pic"]},
            )
        else:  # m4a
            fake_audio = SimpleNamespace(
                info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
                tags={"\xa9lyr": ["M4A lyrics"], "covr": [b"\xff\xd8\xff"]},
            )

        monkeypatch.setattr(downloader.mutagen, "File", lambda _p: fake_audio)

        info = inspect_audio_file(audio_path)
        assert info["path"] == audio_path
        assert info["format"] == fmt
        assert info["bitrate_kbps"] == expected_kbps
        assert info["sample_rate"] == sample_rate
        assert info["is_lossless"] is expected_lossless
        assert info["size_bytes"] == 4096
        assert info["has_lyrics"] is True
        assert info["has_cover"] is True
        assert info["corrupt"] is False

        # Verify empty/absent metadata returns has_lyrics=False and has_cover=False
        bare_audio = SimpleNamespace(
            info=SimpleNamespace(bitrate=raw_bitrate, sample_rate=sample_rate),
            tags={},
            pictures=[],
        )
        monkeypatch.setattr(downloader.mutagen, "File", lambda _p: bare_audio)
        bare_info = inspect_audio_file(audio_path)
        assert bare_info["has_lyrics"] is False
        assert bare_info["has_cover"] is False
        assert bare_info["corrupt"] is False

    def test_inspect_audio_file_real_tiny_corrupt_and_missing_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Real tiny file (<= 1024 bytes)
        tiny_file = tmp_path / "tiny.mp3"
        tiny_file.write_bytes(b"\x00" * 256)
        tiny_info = inspect_audio_file(tiny_file)
        assert tiny_info["corrupt"] is True
        assert tiny_info["format"] == "mp3"
        assert tiny_info["size_bytes"] == 256

        # Real corrupt file (> 1024 bytes of invalid garbage, using real mutagen.File)
        corrupt_file = tmp_path / "corrupt.flac"
        corrupt_file.write_bytes(b"NOT_A_VALID_FLAC_STREAM_" * 100)
        corrupt_info = inspect_audio_file(corrupt_file)
        assert corrupt_info["corrupt"] is True
        assert corrupt_info["format"] == "flac"
        assert corrupt_info["is_lossless"] is True
        assert corrupt_info["size_bytes"] > 1024

        # Missing file
        missing_info = inspect_audio_file(tmp_path / "missing.opus")
        assert missing_info["corrupt"] is True
        assert missing_info["size_bytes"] == 0
        assert missing_info["format"] == "opus"

        # Exception inside mutagen.File is caught safely
        def _boom(_p: Path) -> Any:
            raise RuntimeError("mutagen failure")

        monkeypatch.setattr(downloader.mutagen, "File", _boom)
        boom_info = inspect_audio_file(corrupt_file)
        assert boom_info["corrupt"] is True

    @pytest.mark.parametrize(
        ("existing_info", "target_format", "target_bitrate", "expected_upgradeable", "expected_reason"),
        [
            # Corrupt / tiny files are always upgradeable
            (
                {"format": "mp3", "bitrate_kbps": 320, "size_bytes": 4096, "is_lossless": False, "corrupt": True},
                "mp3",
                "320k",
                True,
                "Incomplete / corrupt file",
            ),
            (
                {"format": "flac", "bitrate_kbps": 950, "size_bytes": 512, "is_lossless": True, "corrupt": False},
                "flac",
                "320k",
                True,
                "Incomplete / corrupt file",
            ),
            # Cross-format mismatches
            (
                {"format": "mp3", "bitrate_kbps": 320, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "flac",
                "320k",
                True,
                "MP3 320k → FLAC",
            ),
            (
                {"format": "m4a", "bitrate_kbps": 128, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "mp3",
                "320k",
                True,
                "M4A 128k → MP3 320k",
            ),
            (
                {"format": "ogg", "bitrate_kbps": 192, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "opus",
                "256k",
                True,
                "OGG 192k → OPUS 256k",
            ),
            (
                {"format": "ogg", "bitrate_kbps": 0, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "opus",
                "256k",
                True,
                "OGG → OPUS 256k",
            ),
            (
                {"format": "flac", "bitrate_kbps": 980, "size_bytes": 4096, "is_lossless": True, "corrupt": False},
                "mp3",
                "320k",
                True,
                "FLAC → MP3 320k",
            ),
            # Same format, lower bitrate
            (
                {"format": "mp3", "bitrate_kbps": 128, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "mp3",
                "320k",
                True,
                "128k → 320k",
            ),
            (
                {"format": "opus", "bitrate_kbps": 128, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "opus",
                "256k",
                True,
                "128k → 256k",
            ),
            (
                {"format": "mp3", "bitrate_kbps": 295, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "mp3",
                "320k",
                True,
                "295k → 320k",
            ),
            # VBR tolerance check (within 24 kbps tolerance -> NOT upgradeable)
            (
                {"format": "mp3", "bitrate_kbps": 312, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "mp3",
                "320k",
                False,
                "Up to date",
            ),
            (
                {"format": "mp3", "bitrate_kbps": 296, "size_bytes": 4096, "is_lossless": False, "corrupt": False},
                "mp3",
                "320k",
                False,
                "Up to date",
            ),
            # Same lossless format -> up to date
            (
                {"format": "flac", "bitrate_kbps": 950, "size_bytes": 4096, "is_lossless": True, "corrupt": False},
                "flac",
                "320k",
                False,
                "Up to date",
            ),
            (
                {"format": "wav", "bitrate_kbps": 1411, "size_bytes": 4096, "is_lossless": True, "corrupt": False},
                "wav",
                "320k",
                False,
                "Up to date",
            ),
        ],
    )
    def test_is_track_upgradeable(
        self,
        existing_info: dict[str, Any],
        target_format: str,
        target_bitrate: str,
        expected_upgradeable: bool,
        expected_reason: str,
    ) -> None:
        upgradeable, reason = is_track_upgradeable(existing_info, target_format, target_bitrate)
        assert upgradeable is expected_upgradeable
        assert reason == expected_reason

    def test_scan_local_tracks_cross_format_backups_collisions_and_duplicates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        playlist_dir = tmp_path / "Audiophile Mix"
        playlist_dir.mkdir()

        # Cross-format match (Song.mp3 when target is flac)
        (playlist_dir / "Artist - Song.mp3").write_bytes(b"\x00" * 4096)
        # Same-format lossless match (Other.flac when target is flac)
        (playlist_dir / "Artist - Other.flac").write_bytes(b"\x00" * 8192)
        # Hidden atomic upgrade backup files MUST be ignored
        (playlist_dir / ".Artist - Song.spodo_upgrade_bak.flac").write_bytes(b"\x00" * 8192)
        (playlist_dir / ".Artist - BackupOnly.spodo_upgrade_bak.mp3").write_bytes(b"\x00" * 4096)
        # Colliding filenames across different Spotify IDs
        (playlist_dir / "Artist - Collide.mp3").write_bytes(b"\x00" * 4096)
        (playlist_dir / "Artist - Collide (2).flac").write_bytes(b"\x00" * 8192)
        # Both MP3 and FLAC exist for the same stem -> target format (FLAC) wins
        (playlist_dir / "Artist - Both.mp3").write_bytes(b"\x00" * 9000)
        (playlist_dir / "Artist - Both.flac").write_bytes(b"\x00" * 4096)

        def fake_inspect(file_path: Path) -> dict[str, Any]:
            ext = file_path.suffix.lstrip(".").lower()
            is_lossless = ext in ("flac", "wav")
            return {
                "path": file_path,
                "format": ext,
                "bitrate_kbps": 950 if is_lossless else 320,
                "sample_rate": 44100,
                "is_lossless": is_lossless,
                "size_bytes": file_path.stat().st_size,
                "has_lyrics": False,
                "has_cover": True,
                "corrupt": False,
            }

        monkeypatch.setattr(downloader, "inspect_audio_file", fake_inspect)

        tracks = [
            {"id": "t_song", "artists": "Artist", "name": "Song"},        # 0: Song.mp3 -> upgradeable
            {"id": "t_song", "artists": "Artist", "name": "Song"},        # 1: dup Spotify ID -> upgradeable copy
            {"id": "t_other", "artists": "Artist", "name": "Other"},      # 2: Other.flac -> up to date
            {"id": "t_bak", "artists": "Artist", "name": "BackupOnly"},   # 3: only .spodo_upgrade_bak. -> ignored
            {"id": "t_c1", "artists": "Artist", "name": "Collide"},       # 4: Collide.mp3 -> upgradeable
            {"id": "t_c2", "artists": "Artist", "name": "Collide"},       # 5: Collide (2).flac -> up to date
            {"id": "t_both", "artists": "Artist", "name": "Both"},        # 6: Both.flac preferred -> up to date
            {"id": "t_miss", "artists": "Artist", "name": "Missing"},     # 7: missing
            {"id": "t_miss", "artists": "Artist", "name": "Missing"},     # 8: dup ID of missing -> missing
        ]

        scanned = scan_local_tracks(
            tracks,
            str(tmp_path),
            folder_name="Audiophile Mix",
            output_format="flac",
            bitrate="320k",
            create_subfolder=True,
        )

        assert set(scanned.keys()) == {0, 1, 2, 4, 5, 6}
        assert scanned[0]["format"] == "mp3"
        assert scanned[0]["upgradeable"] is True
        assert scanned[0]["reason"] == "MP3 320k → FLAC"

        # Duplicate Spotify ID gets an independent copy of the scan result
        assert scanned[1] == scanned[0]
        assert scanned[1] is not scanned[0]

        assert scanned[2]["format"] == "flac"
        assert scanned[2]["upgradeable"] is False
        assert scanned[2]["reason"] == "Up to date"

        assert scanned[4]["path"].name == "Artist - Collide.mp3"
        assert scanned[4]["upgradeable"] is True
        assert scanned[5]["path"].name == "Artist - Collide (2).flac"
        assert scanned[5]["upgradeable"] is False

        assert scanned[6]["path"].name == "Artist - Both.flac"
        assert scanned[6]["upgradeable"] is False

        # Edge cases: empty inputs, missing music_dir, or scan_all_subfolders=False return {}
        assert scan_local_tracks([], str(tmp_path)) == {}
        assert scan_local_tracks(tracks, "   ") == {}
        assert scan_local_tracks(tracks, str(tmp_path / "does_not_exist")) == {}
        assert (
            scan_local_tracks(
                tracks,
                str(tmp_path),
                folder_name="No Such Folder",
                scan_all_subfolders=False,
            )
            == {}
        )

        # Default scan_all_subfolders=True discovers matches in sibling folders inside music_dir
        cross_folder = scan_local_tracks(
            tracks,
            str(tmp_path),
            folder_name="No Such Folder",
            output_format="flac",
            bitrate="320k",
        )
        assert set(cross_folder.keys()) == {0, 1, 2, 4, 5, 6}
        assert cross_folder[0]["in_target_folder"] is False
        assert cross_folder[0]["relative_folder"] == "Audiophile Mix"
        assert scanned[0]["in_target_folder"] is True

        # Track-number prefix matching (e.g. '03 - Artist - Numbered.mp3' matches 'Artist - Numbered')
        (playlist_dir / "03 - Artist - Numbered.mp3").write_bytes(b"\x00" * 4096)
        numbered = scan_local_tracks(
            [{"id": "t_num", "artists": "Artist", "name": "Numbered"}],
            str(tmp_path),
            folder_name="No Such Folder",
            output_format="mp3",
            bitrate="320k",
        )
        assert 0 in numbered
        assert numbered[0]["path"].name == "03 - Artist - Numbered.mp3"

    def test_atomic_same_format_upgrade_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        existing_mp3 = tmp_path / "Artist - Song.mp3"
        existing_mp3.write_bytes(b"OLD_128K_" + b"\x11" * 2048)
        existing_lrc = tmp_path / "Artist - Song.lrc"
        existing_lrc.write_text("[00:01.00] Existing lyrics\n", encoding="utf-8")

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 128,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": False,
                "has_cover": True,
                "corrupt": False,
            },
        )

        new_payload = b"NEW_320K_" + b"\x22" * 4096

        class SucceedingYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> SucceedingYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                (out_dir / f"{stem}.mp3").write_bytes(new_payload)

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", SucceedingYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
            upgrade_existing=True,
        )
        tracks = [{"id": "u1", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        assert existing_mp3.read_bytes() == new_payload
        assert existing_lrc.read_text(encoding="utf-8") == "[00:01.00] Existing lyrics\n"
        assert not list(tmp_path.glob("*.spodo_upgrade_bak.*"))
        assert dl.last_upgraded_count == 1
        assert dl.last_skipped_count == 0
        assert dl.failed_tracks == []
        assert (0, "upgraded", "Artist - Song.mp3") in statuses

    def test_atomic_same_format_upgrade_failure_restores_backup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        original_bytes = b"ORIGINAL_128K_" + b"\xaa" * 2048
        existing_mp3 = tmp_path / "Artist - Song.mp3"
        existing_mp3.write_bytes(original_bytes)
        existing_lrc = tmp_path / "Artist - Song.lrc"
        existing_lrc.write_text("[00:02.00] Keep me\n", encoding="utf-8")

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 128,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": False,
                "has_cover": False,
                "corrupt": False,
            },
        )

        class FailingYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> FailingYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                # Simulate a broken tiny output + temp file before erroring
                (out_dir / f"{stem}.mp3").write_bytes(b"corrupt")
                (out_dir / f"{stem}.webm.part").write_bytes(b"partial")
                raise RuntimeError("Simulated download failure")

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", FailingYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
            upgrade_existing=True,
        )
        tracks = [{"id": "u2", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        assert existing_mp3.is_file()
        assert existing_mp3.read_bytes() == original_bytes
        assert existing_lrc.read_text(encoding="utf-8") == "[00:02.00] Keep me\n"
        assert not list(tmp_path.glob("*.spodo_upgrade_bak.*"))
        assert not list(tmp_path.glob("*.part"))
        assert dl.last_upgraded_count == 0
        assert len(dl.failed_tracks) == 1
        assert any(idx == 0 and status == "failed" for idx, status, _ in statuses)

    def test_atomic_same_format_upgrade_cancelled_restores_backup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        original_bytes = b"ORIGINAL_BEFORE_CANCEL_" + b"\xbb" * 2048
        existing_mp3 = tmp_path / "Artist - Song.mp3"
        existing_mp3.write_bytes(original_bytes)
        existing_lrc = tmp_path / "Artist - Song.lrc"
        existing_lrc.write_text("[00:03.00] Untouched\n", encoding="utf-8")

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 128,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": False,
                "has_cover": False,
                "corrupt": False,
            },
        )

        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
            upgrade_existing=True,
        )

        class CancellingUpgradeYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> CancellingUpgradeYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                (out_dir / f"{stem}.webm.part").write_bytes(b"partial")
                dl.cancel()
                raise DownloadCancelled("Cancelled by user")

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", CancellingUpgradeYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        tracks = [{"id": "u3", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        assert existing_mp3.is_file()
        assert existing_mp3.read_bytes() == original_bytes
        assert existing_lrc.read_text(encoding="utf-8") == "[00:03.00] Untouched\n"
        assert not list(tmp_path.glob("*.spodo_upgrade_bak.*"))
        assert not list(tmp_path.glob("*.part"))
        assert dl.last_upgraded_count == 0
        assert dl.failed_tracks == []
        assert (0, "cancelled", "") in statuses

    @pytest.mark.parametrize("replace_old_format", [True, False])
    def test_atomic_cross_format_upgrade_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_old_format: bool
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)

        old_bytes = b"OLD_MP3_320K_" + b"\x33" * 2048
        old_mp3 = tmp_path / "Artist - Song.mp3"
        old_mp3.write_bytes(old_bytes)
        lrc_path = tmp_path / "Artist - Song.lrc"
        lrc_path.write_text("[00:05.00] Sidecar preserved\n", encoding="utf-8")
        new_flac_bytes = b"fLaC" + b"\x44" * 4096

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 320,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": False,
                "has_cover": True,
                "corrupt": False,
            },
        )

        # Verify old_mp3 STILL exists during tagging (deleted ONLY after FLAC succeeds)
        old_existed_during_tag: list[bool] = []

        def fake_tag(
            filepath: Path,
            track: dict,
            fmt: str,
            art_data: bytes | None,
            lyrics_text: str = "",
        ) -> None:
            old_existed_during_tag.append(old_mp3.is_file())

        monkeypatch.setattr(downloader, "_tag_file", fake_tag)

        class FlacYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> FlacYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                (out_dir / f"{stem}.flac").write_bytes(new_flac_bytes)

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", FlacYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="flac",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
            upgrade_existing=True,
            replace_old_format=replace_old_format,
        )
        tracks = [{"id": "u4", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        new_flac = tmp_path / "Artist - Song.flac"
        assert new_flac.is_file()
        assert new_flac.read_bytes() == new_flac_bytes
        assert old_existed_during_tag == [True]
        assert lrc_path.is_file()
        assert lrc_path.read_text(encoding="utf-8") == "[00:05.00] Sidecar preserved\n"

        if replace_old_format:
            assert not old_mp3.exists()
        else:
            assert old_mp3.is_file()
            assert old_mp3.read_bytes() == old_bytes

        assert dl.last_upgraded_count == 1
        assert dl.last_skipped_count == 0
        assert (0, "upgraded", "Artist - Song.flac") in statuses

    def test_atomic_cross_format_upgrade_failure_leaves_old_files_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        old_bytes = b"KEEP_OLD_MP3_" + b"\x55" * 2048
        old_mp3 = tmp_path / "Artist - Song.mp3"
        old_mp3.write_bytes(old_bytes)
        lrc_path = tmp_path / "Artist - Song.lrc"
        lrc_path.write_text("[00:06.00] Intact sidecar\n", encoding="utf-8")

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 320,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": False,
                "has_cover": True,
                "corrupt": False,
            },
        )

        class FailingFlacYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> FailingFlacYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def extract_info(self, query: str, download: bool = False) -> dict[str, Any]:
                return {"entries": [{"id": "vid1", "title": query, "duration": 180}]}

            def download(self, urls: list[str]) -> None:
                out_dir = Path(self.opts["paths"]["home"])
                tmpl = self.opts["outtmpl"]["default"].replace("%%", "%")
                stem = tmpl.removesuffix(".%(ext)s")
                (out_dir / f"{stem}.flac").write_bytes(b"tiny_bad")
                raise RuntimeError("Conversion failed")

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", FailingFlacYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="flac",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            embed_lyrics=False,
            upgrade_existing=True,
            replace_old_format=True,
        )
        tracks = [{"id": "u5", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        assert old_mp3.is_file()
        assert old_mp3.read_bytes() == old_bytes
        assert lrc_path.is_file()
        assert lrc_path.read_text(encoding="utf-8") == "[00:06.00] Intact sidecar\n"
        assert not (tmp_path / "Artist - Song.flac").exists()
        assert dl.last_upgraded_count == 0
        assert len(dl.failed_tracks) == 1
        assert any(idx == 0 and status == "failed" for idx, status, _ in statuses)

    def test_upgrade_existing_skips_already_up_to_date_track(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(downloader, "find_ffmpeg", lambda: str(tmp_path / "ffmpeg.exe"))
        monkeypatch.setattr(downloader, "_fetch_album_art", lambda *a, **kw: None)
        monkeypatch.setattr(downloader, "_tag_file", lambda *a, **kw: None)

        existing_bytes = b"ALREADY_320K_" + b"\x77" * 4096
        existing_mp3 = tmp_path / "Artist - Song.mp3"
        existing_mp3.write_bytes(existing_bytes)

        monkeypatch.setattr(
            downloader,
            "inspect_audio_file",
            lambda p: {
                "path": p,
                "format": "mp3",
                "bitrate_kbps": 320,
                "sample_rate": 44100,
                "is_lossless": False,
                "size_bytes": p.stat().st_size,
                "has_lyrics": True,
                "has_cover": True,
                "corrupt": False,
            },
        )

        ydl_invocations: list[str] = []

        class GuardYoutubeDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self.opts = opts

            def __enter__(self) -> GuardYoutubeDL:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def download(self, urls: list[str]) -> None:
                ydl_invocations.extend(urls)
                raise AssertionError("yt-dlp should not be invoked for up-to-date tracks")

        monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", GuardYoutubeDL)

        statuses: list[tuple[int, str, str]] = []
        dl = Downloader(
            music_dir=str(tmp_path),
            output_format="mp3",
            bitrate="320k",
            concurrent_workers=1,
            export_m3u8=False,
            create_subfolder=False,
            skip_existing=True,
            embed_lyrics=False,
            upgrade_existing=True,
        )
        tracks = [{"id": "u6", "artists": "Artist", "name": "Song", "duration_ms": 180_000}]
        dl.download_tracks(tracks, on_track_status=lambda i, s, d: statuses.append((i, s, d)))

        assert ydl_invocations == []
        assert existing_mp3.read_bytes() == existing_bytes
        assert dl.last_skipped_count == 1
        assert dl.last_upgraded_count == 0
        assert dl.failed_tracks == []
        assert (0, "skipped", "Artist - Song.mp3") in statuses
