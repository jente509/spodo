"""Unit tests for ui_helpers.py — headless pure UI utilities."""

from __future__ import annotations

import ast
import csv
from pathlib import Path

import pytest

import ui_helpers

UI_HELPERS_PATH = Path(__file__).resolve().parent.parent / "ui_helpers.py"


class TestGuiToolkitIsolation:
    """Verify ui_helpers stays strictly free of tkinter and customtkinter imports."""

    def test_no_tkinter_or_customtkinter_imports(self) -> None:
        tree = ast.parse(UI_HELPERS_PATH.read_text(encoding="utf-8"))
        forbidden = {"tkinter", "customtkinter"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        assert imported.isdisjoint(forbidden)
        assert "tkinter" not in ui_helpers.__dict__
        assert "customtkinter" not in ui_helpers.__dict__


class TestDurationHelpers:
    """Tests for format_duration() and format_total_duration()."""

    @pytest.mark.parametrize(
        ("ms", "expected"),
        [
            (None, "0:00"),
            (0, "0:00"),
            (-5000, "0:00"),
            ("bad", "0:00"),
            ("65000", "1:05"),
            (True, "0:00"),
            (59_999, "0:59"),
            (65_000, "1:05"),
            (3_661_000, "61:01"),
        ],
    )
    def test_format_duration(self, ms: object, expected: str) -> None:
        assert ui_helpers.format_duration(ms) == expected  # type: ignore[arg-type]

    def test_format_total_duration(self) -> None:
        assert ui_helpers.format_total_duration([]) == "0s"
        assert ui_helpers.format_total_duration([{"duration_ms": 45_000}]) == "45s"
        assert (
            ui_helpers.format_total_duration(
                [{"duration_ms": 60_000}, {"duration_ms": 65_000}]
            )
            == "2m 05s"
        )
        assert (
            ui_helpers.format_total_duration(
                [{"duration_ms": 3_600_000}, {"duration_ms": 720_000}]
            )
            == "1h 12m"
        )
        assert (
            ui_helpers.format_total_duration(
                [{"duration_ms": None}, {}, {"duration_ms": -1000}, {"duration_ms": 90_000}]
            )
            == "1m 30s"
        )


class TestFilterAndUrlExtraction:
    """Tests for filter_track_indices() and extract_spotify_url()."""

    def test_filter_track_indices(self) -> None:
        tracks = [
            {"name": "Bohemian Rhapsody", "artists": "Queen", "album": "A Night at the Opera"},
            {"name": "Around the World", "artists": "Daft Punk", "album": "Homework"},
            {"name": None, "artists": "Radiohead"},
        ]
        assert ui_helpers.filter_track_indices([], "queen") == []
        assert ui_helpers.filter_track_indices(tracks, "") == [0, 1, 2]
        assert ui_helpers.filter_track_indices(tracks, "   ") == [0, 1, 2]
        assert ui_helpers.filter_track_indices(tracks, "rhapsody") == [0]
        assert ui_helpers.filter_track_indices(tracks, "DAFT") == [1]
        assert ui_helpers.filter_track_indices(tracks, "opera") == [0]
        assert ui_helpers.filter_track_indices(tracks, "radiohead") == [2]
        assert ui_helpers.filter_track_indices(tracks, "nonexistent") == []

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (
                "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
                "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            ),
            (
                "Check out this playlist! https://open.spotify.com/intl-nl/playlist/37i9dQZF1DXcBWIGoYBM5M?si=12345.",
                "https://open.spotify.com/intl-nl/playlist/37i9dQZF1DXcBWIGoYBM5M?si=12345",
            ),
            (
                "open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy",
                "https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy",
            ),
            (
                "Listen via spotify:playlist:37i9dQZF1DXcBWIGoYBM5M now!",
                "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
            ),
            (
                "Short link https://spotify.link/AbC123_xy",
                "https://spotify.link/AbC123_xy",
            ),
            (
                "Share: spoti.fi/XyZ987-a",
                "https://spoti.fi/XyZ987-a",
            ),
            ("Just normal text with https://example.com/music", None),
            ("", None),
            (None, None),
        ],
    )
    def test_extract_spotify_url(self, text: object, expected: str | None) -> None:
        assert ui_helpers.extract_spotify_url(text) == expected  # type: ignore[arg-type]


class TestCookieBadgeAndOAuthErrors:
    """Tests for format_cookie_badge() and map_oauth_error()."""

    def test_format_cookie_badge(self, tmp_path: Path) -> None:
        assert ui_helpers.format_cookie_badge("none", "", 0) == ("🍪 Cookies: None", "neutral")
        assert ui_helpers.format_cookie_badge("", "", 5) == ("🍪 Cookies: None", "neutral")

        # File mode: empty, valid with count, valid empty, missing
        assert ui_helpers.format_cookie_badge("file", "", 0) == ("🍪 Cookies: No file", "warn")

        cookie_file = tmp_path / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        assert ui_helpers.format_cookie_badge("file", str(cookie_file), 12) == (
            "🍪 cookies.txt (12)",
            "ok",
        )
        assert ui_helpers.format_cookie_badge("file", str(cookie_file), 0) == (
            "🍪 cookies.txt (0)",
            "warn",
        )
        missing_file = tmp_path / "missing.txt"
        assert ui_helpers.format_cookie_badge("file", str(missing_file), 0) == (
            "🍪 missing.txt (missing)",
            "warn",
        )

        # Browser mode: synced vs unsynced
        assert ui_helpers.format_cookie_badge("firefox", "", 42) == ("🍪 Firefox (42)", "ok")
        assert ui_helpers.format_cookie_badge("chrome", "", 0) == ("🍪 Chrome (not synced)", "warn")

    def test_map_oauth_error(self) -> None:
        uri = "http://127.0.0.1:4321/callback"

        port_msg = ui_helpers.map_oauth_error(OSError("[WinError 10048] Only one usage"), uri)
        assert "4321" in port_msg
        assert "already in use" in port_msg

        addr_msg = ui_helpers.map_oauth_error(OSError("Address already in use"), "")
        assert "3001" in addr_msg

        inv_msg = ui_helpers.map_oauth_error(RuntimeError("error: invalid_client"), uri)
        assert "Invalid Client ID or Client Secret" in inv_msg

        redir_msg = ui_helpers.map_oauth_error(RuntimeError("INVALID_REDIRECT_URI mismatch"), uri)
        assert uri in redir_msg

        denied_msg = ui_helpers.map_oauth_error(RuntimeError("user access_denied"), uri)
        assert "cancelled or access was denied" in denied_msg

        timeout_msg = ui_helpers.map_oauth_error(TimeoutError("Request timed out"), uri)
        assert "timed out" in timeout_msg.lower()

        generic_msg = ui_helpers.map_oauth_error(ValueError("\x1b[31mSomething failed\x1b[0m"), uri)
        assert generic_msg == "Something failed"

        empty_msg = ui_helpers.map_oauth_error(RuntimeError(""), uri)
        assert empty_msg == "RuntimeError"


class TestProgressAndEta:
    """Tests for compute_download_progress() and format_eta()."""

    def test_compute_download_progress(self) -> None:
        assert ui_helpers.compute_download_progress(0, 0, 0) == (0.0, "0 / 0 downloaded")
        assert ui_helpers.compute_download_progress(2, 0, 5) == (0.4, "2 / 5 downloaded")
        assert ui_helpers.compute_download_progress(5, 0, 5) == (1.0, "5 / 5 downloaded")
        assert ui_helpers.compute_download_progress(3, 1, 5) == (
            0.8,
            "3 / 5 downloaded (1 failed)",
        )

        # Cancelled early MUST NOT jump to 1.0
        prog, label = ui_helpers.compute_download_progress(2, 0, 10, cancelled=True)
        assert prog == pytest.approx(0.2)
        assert prog < 1.0
        assert label == "Stopped — 2 / 10 downloaded"

        prog_fail, label_fail = ui_helpers.compute_download_progress(1, 2, 10, cancelled=True)
        assert prog_fail == pytest.approx(0.3)
        assert label_fail == "Stopped — 1 / 10 downloaded (2 failed)"

    def test_format_eta(self) -> None:
        assert ui_helpers.format_eta(10.0, 0, 0) == ""
        assert ui_helpers.format_eta(-1.0, 1, 5) == ""
        assert ui_helpers.format_eta(0.0, 0, 5) == ""
        assert ui_helpers.format_eta(12.0, 0, 5) == "Elapsed 12s"
        assert ui_helpers.format_eta(75.0, 5, 5) == "Elapsed 1m 15s"
        assert ui_helpers.format_eta(20.0, 2, 10) == "ETA ~1m 20s"
        assert ui_helpers.format_eta(3600.0, 1, 3) == "ETA ~2h 00m"


class TestSettingsValidationAndMiscHelpers:
    """Tests for validate_settings(), truncate_middle(), strip_ansi(), and clamp_geometry()."""

    def test_validate_settings(self, tmp_path: Path) -> None:
        cookie_file = tmp_path / "cookies.txt"
        cookie_file.write_text("# cookies\n", encoding="utf-8")

        valid_cfg = {
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "http://127.0.0.1:3001/api/callback",
            "cookie_source": "file",
            "cookie_file": str(cookie_file),
            "concurrent_downloads": 2,
            "output_format": "mp3",
            "bitrate": "320k",
        }
        assert ui_helpers.validate_settings(valid_cfg) == []

        assert ui_helpers.validate_settings("bad") != []  # type: ignore[arg-type]

        # Missing cookie file
        errs_missing_file = ui_helpers.validate_settings(
            {**valid_cfg, "cookie_file": str(tmp_path / "does_not_exist.txt")}
        )
        assert any("does not exist" in e for e in errs_missing_file)

        errs_empty_file = ui_helpers.validate_settings({**valid_cfg, "cookie_file": ""})
        assert any("cookies.txt" in e for e in errs_empty_file)

        # Partial Spotify credentials
        errs_partial = ui_helpers.validate_settings(
            {**valid_cfg, "client_id": "abc123", "client_secret": ""}
        )
        assert any("Client ID and Client Secret" in e for e in errs_partial)

        # Bad redirect URI
        errs_redirect = ui_helpers.validate_settings(
            {**valid_cfg, "redirect_uri": "ftp://127.0.0.1/callback"}
        )
        assert any("http://" in e for e in errs_redirect)

        # Bad concurrent_downloads
        for bad_conc in (0, 5, "abc", True):
            errs_conc = ui_helpers.validate_settings(
                {**valid_cfg, "concurrent_downloads": bad_conc}
            )
            assert any("Concurrent downloads" in e for e in errs_conc)

        # Unsupported format & bitrate
        errs_fmt = ui_helpers.validate_settings(
            {**valid_cfg, "output_format": "aac", "bitrate": "64k"}
        )
        assert len(errs_fmt) == 2

        # Filename template validation: valid presets and empty/None pass
        for good_tmpl in (
            None,
            "",
            "{artists} - {title}",
            "{track_number:02d} - {title}",
            "{album} - {track_number:02d} - {title}",
            "{year} - {primary_artist} - {name}",
        ):
            assert ui_helpers.validate_settings({**valid_cfg, "filename_template": good_tmpl}) == []

        # Filename template validation: unclosed brace, unknown key, attribute traversal, positional, non-string, empty output
        for bad_tmpl in (
            "{artists - {title}",
            "{bogus} - {title}",
            "{title.__class__}",
            "{} - {title}",
            "{0} - {title}",
            ":::?*<>",
            123,
        ):
            errs_tmpl = ui_helpers.validate_settings({**valid_cfg, "filename_template": bad_tmpl})
            assert len(errs_tmpl) >= 1, f"Expected error for template {bad_tmpl!r}"

        # Speed limit validation: valid presets pass
        for good_speed in (None, "", "unlimited", "Unlimited", "1M", "2M", "5M", "10M"):
            assert ui_helpers.validate_settings({**valid_cfg, "speed_limit": good_speed}) == []

        # Speed limit validation: invalid values rejected
        for bad_speed in ("99M", "fast", 100):
            errs_speed = ui_helpers.validate_settings({**valid_cfg, "speed_limit": bad_speed})
            assert any("speed limit" in e.lower() for e in errs_speed)

    def test_truncate_middle(self) -> None:
        assert ui_helpers.truncate_middle("", 20) == ""
        assert ui_helpers.truncate_middle("hello", 0) == ""
        assert ui_helpers.truncate_middle("short.mp3", 20) == "short.mp3"
        assert ui_helpers.truncate_middle("abcdefghij", 4) == "abcd"

        long_path = "C:/Users/username/Music/Playlists/FavoriteSongs2026/track.mp3"
        truncated = ui_helpers.truncate_middle(long_path, max_len=24)
        assert len(truncated) == 24
        assert "…" in truncated
        assert truncated.startswith("C:/Users/")
        assert truncated.endswith("track.mp3")

    def test_strip_ansi(self) -> None:
        assert ui_helpers.strip_ansi("") == ""
        assert ui_helpers.strip_ansi("plain text") == "plain text"
        assert ui_helpers.strip_ansi("\x1b[0;32m45.2%\x1b[0m") == "45.2%"
        assert ui_helpers.strip_ansi("\x1b]0;Window Title\x07Done") == "Done"

    def test_clamp_geometry(self) -> None:
        assert ui_helpers.clamp_geometry("1000x700+100+50", 1920, 1080) == "1000x700+100+50"
        assert ui_helpers.clamp_geometry("1000x700", 1920, 1080) == "1000x700"

        # Below min size -> clamped up to min_w/min_h
        assert ui_helpers.clamp_geometry("400x300+10+10", 1920, 1080) == "800x600+10+10"

        # Off-screen negative & too-large coordinates
        assert ui_helpers.clamp_geometry("1000x700-200+-50", 1920, 1080) == "1000x700+0+0"
        assert ui_helpers.clamp_geometry("1000x700+5000+3000", 1920, 1080) == "1000x700+920+380"

        # Larger than screen -> clamped to screen size
        assert ui_helpers.clamp_geometry("3000x2000+100+100", 1920, 1080) == "1920x1080+0+0"

        # Malformed / invalid inputs
        assert ui_helpers.clamp_geometry("not-a-geometry", 1920, 1080) is None
        assert ui_helpers.clamp_geometry("", 1920, 1080) is None
        assert ui_helpers.clamp_geometry("1000x700+10+10", 0, 1080) is None


class TestV2Helpers:
    """Tests for v2.0 UI helpers: sorting, previews, CSV export, recent URLs, summary, quality pill."""

    def test_sort_track_indices(self) -> None:
        tracks = [
            {"name": "zeta", "artists": "Beta", "album": "Album B", "duration_ms": 200_000},
            {"name": "Alpha", "artists": "alpha", "album": "album a", "duration_ms": None},
            {"name": "alpha", "artists": "Gamma", "album": "Album C", "duration_ms": 120_000},
            {"name": "Middle", "artists": "Alpha", "album": "Album A", "duration_ms": 300_000},
        ]

        # Empty, None, and unrecognized keys
        assert ui_helpers.sort_track_indices([], "title") == []
        assert ui_helpers.sort_track_indices(tracks, None) == [0, 1, 2, 3]
        assert ui_helpers.sort_track_indices(tracks, "unknown_key") == [0, 1, 2, 3]

        # Original ascending / descending
        assert ui_helpers.sort_track_indices(tracks, "original") == [0, 1, 2, 3]
        assert ui_helpers.sort_track_indices(tracks, "original", descending=True) == [3, 2, 1, 0]

        # Title: case-insensitive + stable tie-breaking (index 1 "Alpha" before index 2 "alpha")
        assert ui_helpers.sort_track_indices(tracks, "title") == [1, 2, 3, 0]
        assert ui_helpers.sort_track_indices(tracks, "title", descending=True) == [0, 3, 1, 2]

        # Artist: case-insensitive + stable tie-breaking (index 1 "alpha" before index 3 "Alpha")
        assert ui_helpers.sort_track_indices(tracks, "artist") == [1, 3, 0, 2]
        assert ui_helpers.sort_track_indices(tracks, "artist", descending=True) == [2, 0, 1, 3]

        # Album: case-insensitive + stable tie-breaking (index 1 "album a" before index 3 "Album A")
        assert ui_helpers.sort_track_indices(tracks, "album") == [1, 3, 0, 2]
        assert ui_helpers.sort_track_indices(tracks, "album", descending=True) == [2, 0, 1, 3]

        # Duration: None treated as 0
        assert ui_helpers.sort_track_indices(tracks, "duration") == [1, 2, 0, 3]
        assert ui_helpers.sort_track_indices(tracks, "duration", descending=True) == [3, 0, 2, 1]

    def test_format_filename_preview(self) -> None:
        assert (
            ui_helpers.format_filename_preview("{artists} - {title}", "mp3")
            == "Daft Punk, Pharrell Williams - Get Lucky.mp3"
        )
        assert (
            ui_helpers.format_filename_preview("{track_number:02d} - {title}", ".flac")
            == "08 - Get Lucky.flac"
        )
        assert (
            ui_helpers.format_filename_preview(
                "{album} - {track_number:02d} - {title}", "FLAC"
            )
            == "Random Access Memories - 08 - Get Lucky.flac"
        )
        assert (
            ui_helpers.format_filename_preview("{year} - {primary_artist} - {title}", "ogg")
            == "2013 - Daft Punk - Get Lucky.ogg"
        )

        # Invalid templates fall back to default preview stem
        assert (
            ui_helpers.format_filename_preview("{bogus}", "mp3")
            == "Daft Punk, Pharrell Williams - Get Lucky.mp3"
        )
        assert (
            ui_helpers.format_filename_preview("{artists - {title}", "wav")
            == "Daft Punk, Pharrell Williams - Get Lucky.wav"
        )
        assert (
            ui_helpers.format_filename_preview("", "mp3")
            == "Daft Punk, Pharrell Williams - Get Lucky.mp3"
        )

        # Invalid filename characters are sanitized out
        assert (
            ui_helpers.format_filename_preview("{primary_artist}: {title}?*", "mp3")
            == "Daft Punk Get Lucky.mp3"
        )

    def test_export_tracks_csv(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "exports" / "playlist.csv"
        tracks = [
            {
                "id": "4cOdK2wGLETKBW3PvgPWqT",
                "name": "Get Lucky",
                "artists": "Daft Punk, Pharrell Williams",
                "album": "Random Access Memories",
                "duration_ms": 248_000,
                "release_date": "2013-05-17",
                "isrc": "USQX91300108",
            },
            "not-a-dict",
            {
                "name": "Local Track",
                "artists": "Indie Artist",
                "album": "Demo",
                "duration_ms": None,
                "spotify_url": "https://open.spotify.com/track/fallback123",
            },
        ]

        count = ui_helpers.export_tracks_csv(tracks, csv_path)  # type: ignore[arg-type]
        assert count == 2
        assert csv_path.is_file()

        # Verify UTF-8 BOM for Excel compatibility
        raw_bytes = csv_path.read_bytes()
        assert raw_bytes.startswith(b"\xef\xbb\xbf")

        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))

        assert rows[0] == [
            "#",
            "Title",
            "Artists",
            "Album",
            "Duration",
            "Release Date",
            "ISRC",
            "Spotify URL",
        ]
        assert rows[1] == [
            "1",
            "Get Lucky",
            "Daft Punk, Pharrell Williams",
            "Random Access Memories",
            "4:08",
            "2013-05-17",
            "USQX91300108",
            "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        ]
        assert rows[2] == [
            "2",
            "Local Track",
            "Indie Artist",
            "Demo",
            "0:00",
            "",
            "",
            "https://open.spotify.com/track/fallback123",
        ]

        # Empty list writes header only and returns 0
        empty_csv = tmp_path / "empty.csv"
        assert ui_helpers.export_tracks_csv([], empty_csv) == 0
        assert empty_csv.is_file()

    def test_normalize_recent_urls(self) -> None:
        raw = [
            "not-a-dict",
            {"url": ""},
            {"url": 123},
            {"url": "  https://open.spotify.com/playlist/1  ", "title": "  Chill  ", "track_count": "15", "cover_url": " https://img/1 "},
            {"url": "https://open.spotify.com/playlist/1", "title": "Duplicate", "track_count": 99},
            {"url": "https://open.spotify.com/album/2", "title": "   ", "track_count": -5},
            {"url": "https://open.spotify.com/track/3", "title": "Track 3", "track_count": 1},
            {"url": "https://open.spotify.com/track/4", "title": "Track 4", "track_count": 1},
        ]

        normalized = ui_helpers.normalize_recent_urls(raw, limit=3)
        assert normalized == [
            {
                "url": "https://open.spotify.com/playlist/1",
                "title": "Chill",
                "track_count": 15,
                "cover_url": "https://img/1",
            },
            {
                "url": "https://open.spotify.com/album/2",
                "title": "https://open.spotify.com/album/2",
                "track_count": 0,
                "cover_url": "",
            },
            {
                "url": "https://open.spotify.com/track/3",
                "title": "Track 3",
                "track_count": 1,
                "cover_url": "",
            },
        ]

        assert ui_helpers.normalize_recent_urls(raw, limit=0) == []
        assert ui_helpers.normalize_recent_urls("not-a-list") == []

    def test_build_summary_text(self) -> None:
        assert ui_helpers.build_summary_text(5, 0, 0) == "5 downloaded"
        assert ui_helpers.build_summary_text(5, 2, 0) == "5 downloaded • 2 skipped"
        assert ui_helpers.build_summary_text(5, 0, 1) == "5 downloaded • 1 failed"
        assert (
            ui_helpers.build_summary_text(5, 2, 1)
            == "5 downloaded • 2 skipped • 1 failed"
        )
        assert (
            ui_helpers.build_summary_text(3, 0, 0, cancelled=True)
            == "Stopped early — 3 downloaded"
        )
        assert (
            ui_helpers.build_summary_text(3, 1, 2, cancelled=True)
            == "Stopped early — 3 downloaded • 1 skipped • 2 failed"
        )
        assert ui_helpers.build_summary_text(-1, -2, -3) == "0 downloaded"
        # Upgraded counts
        assert ui_helpers.build_summary_text(0, 0, 0, upgraded=5) == "5 upgraded"
        assert (
            ui_helpers.build_summary_text(4, 2, 0, upgraded=5)
            == "4 downloaded • 5 upgraded • 2 skipped"
        )
        assert (
            ui_helpers.build_summary_text(4, 2, 1, upgraded=5)
            == "4 downloaded • 5 upgraded • 2 skipped • 1 failed"
        )
        assert (
            ui_helpers.build_summary_text(0, 0, 0, cancelled=True, upgraded=5)
            == "Stopped early — 5 upgraded"
        )
        assert (
            ui_helpers.build_summary_text(2, 1, 0, cancelled=True, upgraded=5)
            == "Stopped early — 2 downloaded • 5 upgraded • 1 skipped"
        )
        assert ui_helpers.build_summary_text(0, 0, 0, upgraded=-4) == "0 downloaded"

    @pytest.mark.parametrize(
        ("fmt", "bitrate", "workers", "expected"),
        [
            ("mp3", "320k", 2, "MP3 • 320k • 2T"),
            ("ogg", "192k", 4, "OGG • 192k • 4T"),
            ("flac", "320k", 3, "FLAC • Lossless • 3T"),
            ("wav", "128k", 1, "WAV • Lossless • 1T"),
            ("FLAC", "", 0, "FLAC • Lossless • 1T"),
            ("", "", 2, "MP3 • 320k • 2T"),
        ],
    )
    def test_format_quality_pill(
        self, fmt: str, bitrate: str, workers: int, expected: str
    ) -> None:
        assert ui_helpers.format_quality_pill(fmt, bitrate, workers) == expected


class TestV21Helpers:
    """Tests for v2.1 UI helpers: size estimation, multi-URL extraction, status filters, history stats."""

    def test_estimate_download_size_mb(self) -> None:
        assert ui_helpers.estimate_download_size_mb([]) == 0.0
        assert ui_helpers.estimate_download_size_mb(["not-a-dict"]) == 0.0  # type: ignore[list-item]

        tracks = [
            {"name": "Track 1", "duration_ms": 240_000},  # 4 minutes
            {"name": "Track 2", "duration_ms": 180_000},  # 3 minutes
        ]
        total_sec = 420.0
        overhead = 0.15 * 2

        mp3_320 = ui_helpers.estimate_download_size_mb(tracks, "mp3", "320k")
        expected_320 = (total_sec * 320 * 1000.0 / 8.0) / (1024.0 * 1024.0) + overhead
        assert mp3_320 == pytest.approx(expected_320)

        mp3_128 = ui_helpers.estimate_download_size_mb(tracks, "mp3", "128k")
        expected_128 = (total_sec * 128 * 1000.0 / 8.0) / (1024.0 * 1024.0) + overhead
        assert mp3_128 == pytest.approx(expected_128)
        assert mp3_128 < mp3_320

        flac = ui_helpers.estimate_download_size_mb(tracks, "flac", "128k")
        expected_flac = (total_sec * 950 * 1000.0 / 8.0) / (1024.0 * 1024.0) + overhead
        assert flac == pytest.approx(expected_flac)

        wav = ui_helpers.estimate_download_size_mb(tracks, "wav", "128k")
        expected_wav = (total_sec * 1411 * 1000.0 / 8.0) / (1024.0 * 1024.0) + overhead
        assert wav == pytest.approx(expected_wav)
        assert wav > flac > mp3_320

        # Track with duration_ms=None contributes artwork overhead only
        none_dur = ui_helpers.estimate_download_size_mb([{"name": "Unknown", "duration_ms": None}])
        assert none_dur == pytest.approx(0.15)

    @pytest.mark.parametrize(
        ("size_mb", "expected"),
        [
            (0, ""),
            (0.0, ""),
            (-5.0, ""),
            (False, ""),
            ("bad", ""),
            (0.5, "< 1 MB"),
            (5.2, "~5.2 MB"),
            (120.4, "~120 MB"),
            (2048, "~2.0 GB"),
        ],
    )
    def test_format_size_estimate(self, size_mb: object, expected: str) -> None:
        assert ui_helpers.format_size_estimate(size_mb) == expected  # type: ignore[arg-type]

    def test_extract_all_spotify_urls(self) -> None:
        assert ui_helpers.extract_all_spotify_urls("") == []
        assert ui_helpers.extract_all_spotify_urls(None) == []  # type: ignore[arg-type]
        assert ui_helpers.extract_all_spotify_urls("No spotify links https://example.com") == []

        mixed_text = """
        Check out this playlist: https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc123.
        Duplicate playlist (https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc123)!
        My album: open.spotify.com/intl-nl/album/4aawyAB9vmqN3uQ7FjRGTy,
        Track link: "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT";
        Shortlink 1: https://spotify.link/AbC123_xy!
        Shortlink 2: spoti.fi/XyZ987-a)
        URI form: spotify:track:6rqhFgbbKwnb9MLmUQDhG6, and dup spotify:track:6rqhFgbbKwnb9MLmUQDhG6.
        Another URI: spotify:album:1DFixLWuPkv3KT3TnV35m3!
        """
        urls = ui_helpers.extract_all_spotify_urls(mixed_text)
        assert urls == [
            "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc123",
            "https://open.spotify.com/intl-nl/album/4aawyAB9vmqN3uQ7FjRGTy",
            "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            "https://spotify.link/AbC123_xy",
            "https://spoti.fi/XyZ987-a",
            "spotify:track:6rqhFgbbKwnb9MLmUQDhG6",
            "spotify:album:1DFixLWuPkv3KT3TnV35m3",
        ]

    def test_filter_tracks_by_status(self) -> None:
        indices = [3, 0, 2, 1, 4]
        existing = {0, 4}
        failed = {1, 3}

        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "all") == [3, 0, 2, 1, 4]
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "missing") == [3, 2, 1]
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "local") == [0, 4]
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "failed") == [3, 1]
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "  LOCAL ") == [0, 4]
        # Unknown or non-string filter falls back to returning all indices
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, "unknown") == [3, 0, 2, 1, 4]
        assert ui_helpers.filter_tracks_by_status(indices, existing, failed, None) == [3, 0, 2, 1, 4]  # type: ignore[arg-type]

        # Upgrade / upgradeable status filters
        upgradeable = {1, 3}
        assert (
            ui_helpers.filter_tracks_by_status(
                indices, existing, failed, status_filter="upgrade", upgradeable_indices=upgradeable
            )
            == [3, 1]
        )
        assert (
            ui_helpers.filter_tracks_by_status(
                indices,
                existing,
                failed,
                status_filter="upgradeable",
                upgradeable_indices=upgradeable,
            )
            == [3, 1]
        )
        assert (
            ui_helpers.filter_tracks_by_status(
                indices,
                existing,
                failed,
                status_filter="  UPGRADEABLE ",
                upgradeable_indices=upgradeable,
            )
            == [3, 1]
        )
        assert (
            ui_helpers.filter_tracks_by_status(
                indices, existing, failed, status_filter="upgrade", upgradeable_indices=None
            )
            == []
        )

    @pytest.mark.parametrize(
        ("info", "expected"),
        [
            (None, ""),
            ({}, ""),
            ("not-a-dict", ""),
            ({"corrupt": True, "format": "mp3", "bitrate_kbps": 128}, "Corrupt / incomplete"),
            ({"format": "flac", "is_lossless": True, "bitrate_kbps": 980}, "FLAC • Lossless"),
            ({"format": "wav", "is_lossless": True, "bitrate_kbps": 1411}, "WAV • Lossless"),
            ({"format": "wav", "bitrate_kbps": 1411}, "WAV • Lossless"),
            ({"format": "mp3", "bitrate_kbps": 128, "is_lossless": False}, "MP3 • 128k"),
            ({"format": "opus", "bitrate_kbps": 0, "is_lossless": False}, "OPUS"),
            ({"format": "opus"}, "OPUS"),
            ({"path": Path("Artist - Song.m4a"), "bitrate_kbps": 256}, "M4A • 256k"),
        ],
    )
    def test_format_local_audio_badge(self, info: object, expected: str) -> None:
        assert ui_helpers.format_local_audio_badge(info) == expected  # type: ignore[arg-type]

    def test_summarize_history_stats(self) -> None:
        empty = {"sessions": 0, "downloaded": 0, "skipped": 0, "failed": 0}
        assert ui_helpers.summarize_history_stats([]) == empty
        assert ui_helpers.summarize_history_stats("not-a-list") == empty  # type: ignore[arg-type]

        mixed_entries = [
            "invalid",
            None,
            {"downloaded": 10, "skipped": 2, "failed": 1},
            {"completed": 5, "skipped": "3", "failed": -2},  # fallback to "completed"
            {"downloaded": 4, "completed": 99, "skipped": None, "failed": "bad"},  # prefers "downloaded"
        ]
        assert ui_helpers.summarize_history_stats(mixed_entries) == {  # type: ignore[arg-type]
            "sessions": 3,
            "downloaded": 19,
            "skipped": 5,
            "failed": 1,
        }
