"""Unit tests for config.py — defaults, validation, security, and atomic persistence."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import config


@pytest.fixture(autouse=True)
def isolated_config_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate config paths and clear Spotify credential env vars for every test."""
    cfg_dir = tmp_path / "spodo_cfg"
    cfg_file = cfg_dir / "config.json"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config, "HISTORY_FILE", cfg_dir / "history.json")
    monkeypatch.setattr(config, "SPOTIFY_CACHE_PATH", str(cfg_dir / ".spotify_cache"))
    monkeypatch.setattr(config, "PUBLIC_CACHE_PATH", str(cfg_dir / ".spotify_public_cache"))
    monkeypatch.setattr(config, "LOG_FILE", cfg_dir / "spodo.log")
    monkeypatch.delenv("SPOTIFY_CLIENT_ID", raising=False)
    monkeypatch.delenv("SPOTIFY_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(config, "_detect_music_dir", lambda: "")
    return cfg_dir


class TestLoadConfigDefaultsAndValidation:
    """Tests for load_config() merging, clamping, and defensive error handling."""

    def test_defaults_when_config_file_missing(self) -> None:
        cfg = config.load_config()
        assert cfg["output_format"] == "mp3"
        assert cfg["bitrate"] == "320k"
        assert cfg["concurrent_downloads"] == 2
        assert cfg["redirect_uri"] == config.DEFAULT_REDIRECT_URI
        assert cfg["cookie_source"] == "none"
        assert cfg["cookie_file"] == ""
        assert cfg["language"] == "en"
        assert cfg["appearance_mode"] == "dark"
        assert cfg["export_m3u8"] is True
        assert cfg["window_geometry"] == ""
        assert cfg["music_dir"] == ""
        assert cfg["filename_template"] == config.DEFAULT_FILENAME_TEMPLATE
        assert cfg["create_subfolder"] is True
        assert cfg["skip_existing"] is True
        assert cfg["upgrade_existing"] is False
        assert cfg["replace_old_format"] is True
        assert cfg["embed_lyrics"] is True
        assert cfg["save_lrc"] is False
        assert cfg["recent_urls"] == []
        assert cfg["log_expanded"] is True
        assert cfg["normalize_audio"] is False
        assert cfg["speed_limit"] == "unlimited"
        assert cfg["notify_on_complete"] is True
        assert not config.CONFIG_FILE.exists()

    def test_merges_valid_stored_json_and_preserves_falsy_values(self, tmp_path: Path) -> None:
        music_dir = tmp_path / "MyMusic"
        music_dir.mkdir()
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "music_dir": str(music_dir),
                    "output_format": "FLAC",
                    "bitrate": "192k",
                    "concurrent_downloads": 3,
                    "export_m3u8": False,
                    "cookie_source": "FILE",
                    "cookie_file": "",
                    "window_geometry": "",
                    "client_id": "",
                    "client_secret": "",
                }
            ),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["music_dir"] == str(music_dir)
        assert cfg["output_format"] == "flac"
        assert cfg["bitrate"] == "192k"
        assert cfg["concurrent_downloads"] == 3
        assert cfg["export_m3u8"] is False
        assert cfg["cookie_source"] == "file"
        assert cfg["cookie_file"] == ""
        assert cfg["window_geometry"] == ""

    @pytest.mark.parametrize(
        ("raw_value", "expected"),
        [
            (0, 1),
            (-10, 1),
            (1, 1),
            (4, 4),
            (99, 4),
            ("bad", 2),
            ("3", 3),
            (None, 2),
        ],
    )
    def test_clamps_concurrent_downloads(self, raw_value: object, expected: int) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps({"concurrent_downloads": raw_value}),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["concurrent_downloads"] == expected

    def test_handles_corrupt_json(self) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text("{not valid json!!!", encoding="utf-8")

        cfg = config.load_config()
        assert cfg["output_format"] == "mp3"
        assert cfg["concurrent_downloads"] == 2

    @pytest.mark.parametrize("raw_json", ["[]", "null", '"just a string"', "42"])
    def test_handles_non_dict_json(self, raw_json: str) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(raw_json, encoding="utf-8")

        cfg = config.load_config()
        assert isinstance(cfg, dict)
        assert cfg["output_format"] == "mp3"
        assert cfg["concurrent_downloads"] == 2

    @pytest.mark.parametrize("bad_music_dir", [123, ["C:/Music"], True, {"path": "/tmp"}])
    def test_handles_non_string_music_dir(self, bad_music_dir: object) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps({"music_dir": bad_music_dir}),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["music_dir"] == ""

    def test_auto_detects_music_dir_when_unconfigured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        detected = tmp_path / "DetectedMusic"
        detected.mkdir()
        monkeypatch.setattr(config, "_detect_music_dir", lambda: str(detected))

        cfg = config.load_config()
        assert cfg["music_dir"] == str(detected)

    def test_invalid_format_bitrate_and_redirect_fall_back_to_defaults(self) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "output_format": "wma",
                    "bitrate": "999k",
                    "redirect_uri": "   ",
                    "cookie_file": 123,
                    "window_geometry": 456,
                }
            ),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["output_format"] == "mp3"
        assert cfg["bitrate"] == "320k"
        assert cfg["redirect_uri"] == config.DEFAULT_REDIRECT_URI
        assert cfg["cookie_file"] == ""
        assert cfg["window_geometry"] == ""

    @pytest.mark.parametrize("bad_template", ["", "   ", 123, None, ["{title}"]])
    def test_invalid_or_empty_filename_template_falls_back_to_default(
        self, bad_template: object
    ) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps({"filename_template": bad_template}),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["filename_template"] == config.DEFAULT_FILENAME_TEMPLATE

    def test_v2_fields_merge_and_strip_template(self) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "filename_template": "  {track_number:02d} - {title}  ",
                    "create_subfolder": False,
                    "skip_existing": False,
                    "embed_lyrics": False,
                    "save_lrc": True,
                    "log_expanded": False,
                }
            ),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["filename_template"] == "{track_number:02d} - {title}"
        assert cfg["create_subfolder"] is False
        assert cfg["skip_existing"] is False
        assert cfg["embed_lyrics"] is False
        assert cfg["save_lrc"] is True
        assert cfg["log_expanded"] is False

    def test_v21_fields_merge_and_normalize_speed_limit(self) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "normalize_audio": True,
                    "speed_limit": "  2m  ",
                    "notify_on_complete": False,
                }
            ),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["normalize_audio"] is True
        assert cfg["speed_limit"] == "2M"
        assert cfg["notify_on_complete"] is False

    @pytest.mark.parametrize(
        ("raw_upgrade", "raw_replace", "expected_upgrade", "expected_replace"),
        [
            (True, False, True, False),
            (False, True, False, True),
            (1, 0, True, False),
            (0, 1, False, True),
            ("yes", "", True, False),
            ("", "keep", False, True),
            (None, None, False, True),
        ],
    )
    def test_upgrade_fields_bool_coercion_and_defaults(
        self,
        raw_upgrade: object,
        raw_replace: object,
        expected_upgrade: bool,
        expected_replace: bool,
    ) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps(
                {
                    "upgrade_existing": raw_upgrade,
                    "replace_old_format": raw_replace,
                }
            ),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["upgrade_existing"] is expected_upgrade
        assert cfg["replace_old_format"] is expected_replace

    @pytest.mark.parametrize(
        ("raw_speed", "expected"),
        [
            ("unlimited", "unlimited"),
            ("Unlimited", "unlimited"),
            ("  UNLIMITED  ", "unlimited"),
            ("1M", "1M"),
            ("2m", "2M"),
            ("5M", "5M"),
            ("10M", "10M"),
            ("99M", "unlimited"),
            ("fast", "unlimited"),
            ("", "unlimited"),
            ("   ", "unlimited"),
            (123, "unlimited"),
            (None, "unlimited"),
        ],
    )
    def test_speed_limit_validation_and_fallback(
        self, raw_speed: object, expected: str
    ) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps({"speed_limit": raw_speed}),
            encoding="utf-8",
        )

        cfg = config.load_config()
        assert cfg["speed_limit"] == expected

    def test_default_config_recent_urls_never_mutated_across_load_calls(self) -> None:
        assert config.DEFAULT_CONFIG["recent_urls"] == []
        cfg1 = config.load_config()
        assert cfg1["recent_urls"] is not config.DEFAULT_CONFIG["recent_urls"]

        cfg1["recent_urls"].append(
            {"url": "https://open.spotify.com/playlist/abc", "title": "Mix", "track_count": 5}
        )
        config.record_recent_url(cfg1, "https://open.spotify.com/album/xyz", "Album", 10)

        assert config.DEFAULT_CONFIG["recent_urls"] == []
        cfg2 = config.load_config()
        assert cfg2["recent_urls"] == []


class TestRecordRecentUrl:
    """Tests for record_recent_url() deduplication, capping, and defensive validation."""

    def test_deduplicates_moves_to_front_and_updates_metadata(self) -> None:
        cfg: dict = {"recent_urls": []}
        url_a = "https://open.spotify.com/playlist/aaa"
        url_b = "https://open.spotify.com/album/bbb"

        config.record_recent_url(cfg, url_a, "Old Title", track_count=5, cover_url="https://img/old.jpg")
        config.record_recent_url(cfg, url_b, "Album B", track_count=12)
        updated = config.record_recent_url(
            cfg,
            f"  {url_a}  ",
            "  Updated Title  ",
            track_count=20,
            cover_url="  https://img/new.jpg  ",
        )

        assert updated is cfg["recent_urls"]
        assert len(updated) == 2
        assert updated[0] == {
            "url": url_a,
            "title": "Updated Title",
            "track_count": 20,
            "cover_url": "https://img/new.jpg",
        }
        assert updated[1]["url"] == url_b

    def test_caps_recent_urls_at_max_recent_urls(self) -> None:
        cfg: dict = {"recent_urls": []}
        total_added = config.MAX_RECENT_URLS + 5
        for idx in range(total_added):
            config.record_recent_url(
                cfg,
                f"https://open.spotify.com/track/t{idx}",
                f"Track {idx}",
                track_count=idx,
            )

        assert len(cfg["recent_urls"]) == config.MAX_RECENT_URLS
        # Most recent entry is first, oldest entries past MAX_RECENT_URLS are evicted
        assert cfg["recent_urls"][0]["url"] == f"https://open.spotify.com/track/t{total_added - 1}"
        assert cfg["recent_urls"][-1]["url"] == "https://open.spotify.com/track/t5"

    @pytest.mark.parametrize("empty_url", ["", "   ", None, 42])
    def test_ignores_empty_or_invalid_urls(self, empty_url: object) -> None:
        existing_url = "https://open.spotify.com/track/keep"
        cfg: dict = {
            "recent_urls": [
                {"url": existing_url, "title": "Keep Me", "track_count": 1, "cover_url": ""}
            ]
        }

        result = config.record_recent_url(cfg, empty_url, "Ignored", track_count=99)  # type: ignore[arg-type]
        assert len(result) == 1
        assert result[0]["url"] == existing_url
        assert result[0]["title"] == "Keep Me"


class TestCredentialValidation:
    """Tests for placeholder detection and credential completeness checks."""

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "   ",
            "your_client_id_here",
            "YOUR_CLIENT_ID_HERE",
            "your_client_secret_here",
            "jouw_client_id_hier",
            "Jouw_Client_Secret_Hier",
            "your-client-id",
            "your-client-secret",
            "changeme",
            "placeholder",
            "your_custom_token",
            "jouw_eigen_sleutel",
            None,
            12345,
        ],
    )
    def test_is_placeholder_credential_true(self, value: object) -> None:
        assert config.is_placeholder_credential(value) is True  # type: ignore[arg-type]

    def test_is_placeholder_credential_false_for_real_values(self) -> None:
        assert config.is_placeholder_credential("a1b2c3d4e5f6g7h8") is False
        assert config.is_placeholder_credential("  real_secret_value_99  ") is False

    def test_has_valid_spotify_credentials(self) -> None:
        assert config.has_valid_spotify_credentials({"client_id": "real_id", "client_secret": "real_secret"}) is True
        assert config.has_valid_spotify_credentials({"client_id": "real_id", "client_secret": ""}) is False
        assert config.has_valid_spotify_credentials({"client_id": "", "client_secret": "real_secret"}) is False
        assert (
            config.has_valid_spotify_credentials(
                {"client_id": "your_client_id_here", "client_secret": "real_secret"}
            )
            is False
        )
        assert (
            config.has_valid_spotify_credentials(
                {"client_id": "real_id", "client_secret": "jouw_client_secret_hier"}
            )
            is False
        )
        assert config.has_valid_spotify_credentials({}) is False
        assert config.has_valid_spotify_credentials("not-a-dict") is False  # type: ignore[arg-type]


class TestEnvSecretSecurityAndPersistence:
    """Security tests ensuring env-only secrets are never persisted to config.json."""

    def test_env_vars_override_in_memory_without_writing_config(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SPOTIFY_CLIENT_ID", "env_id_secret_123")
        monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "env_secret_456")

        cfg = config.load_config()
        assert cfg["client_id"] == "env_id_secret_123"
        assert cfg["client_secret"] == "env_secret_456"
        assert not config.CONFIG_FILE.exists()

    def test_save_config_strips_env_only_secrets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SPOTIFY_CLIENT_ID", "env_only_id")
        monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "env_only_secret")

        cfg = config.load_config()
        cfg["output_format"] = "flac"
        config.save_config(cfg)

        assert config.CONFIG_FILE.is_file()
        on_disk = json.loads(config.CONFIG_FILE.read_text(encoding="utf-8"))
        assert on_disk["output_format"] == "flac"
        assert on_disk["client_id"] == ""
        assert on_disk["client_secret"] == ""
        assert "env_only_id" not in config.CONFIG_FILE.read_text(encoding="utf-8")
        assert "env_only_secret" not in config.CONFIG_FILE.read_text(encoding="utf-8")

    def test_placeholder_env_vars_do_not_override_stored_credentials(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.CONFIG_FILE.write_text(
            json.dumps({"client_id": "stored_id", "client_secret": "stored_secret"}),
            encoding="utf-8",
        )
        monkeypatch.setenv("SPOTIFY_CLIENT_ID", "your_client_id_here")
        monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "jouw_client_secret_hier")

        cfg = config.load_config()
        assert cfg["client_id"] == "stored_id"
        assert cfg["client_secret"] == "stored_secret"

    def test_get_config_value_reads_without_writing_disk(self) -> None:
        assert not config.CONFIG_FILE.exists()
        assert config.get_config_value("output_format") == "mp3"
        assert config.get_config_value("missing_key", "fallback") == "fallback"
        assert not config.CONFIG_FILE.exists()

    def test_atomic_save_config_round_trip(self, tmp_path: Path) -> None:
        unicode_dir = tmp_path / "Muziek_日本語_éàü"
        unicode_dir.mkdir()
        payload = {
            **config.DEFAULT_CONFIG,
            "music_dir": str(unicode_dir),
            "output_format": "opus",
            "bitrate": "256k",
            "concurrent_downloads": 99,
            "export_m3u8": False,
            "window_geometry": "1280x720+40+60",
            "client_id": "saved_user_id",
            "client_secret": "saved_user_secret",
        }
        config.save_config(payload)

        # Ensure no leftover atomic temp files remain
        leftover_tmps = list(config.CONFIG_DIR.glob(".config_*.tmp"))
        assert leftover_tmps == []

        reloaded = config.load_config()
        assert reloaded["music_dir"] == str(unicode_dir)
        assert reloaded["output_format"] == "opus"
        assert reloaded["bitrate"] == "256k"
        assert reloaded["concurrent_downloads"] == 4
        assert reloaded["export_m3u8"] is False
        assert reloaded["window_geometry"] == "1280x720+40+60"
        assert reloaded["client_id"] == "saved_user_id"
        assert reloaded["client_secret"] == "saved_user_secret"


class TestDownloadHistory:
    """Tests for load_history(), record_download_history(), and clear_download_history()."""

    def test_load_history_missing_corrupt_and_non_list_returns_empty(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        history_file = tmp_path / "history.json"
        monkeypatch.setattr(config, "HISTORY_FILE", history_file)

        # Missing file
        assert config.load_history() == []

        # Corrupt JSON
        history_file.write_text("{invalid json!!!", encoding="utf-8")
        assert config.load_history() == []

        # Non-list JSON payloads
        for raw_json in ("{}", "null", '"string"', "42", "true"):
            history_file.write_text(raw_json, encoding="utf-8")
            assert config.load_history() == []

        # List containing non-dict items filters them out cleanly
        history_file.write_text(
            json.dumps([{"collection_name": "Valid"}, "bad", 123, None]),
            encoding="utf-8",
        )
        assert config.load_history() == [{"collection_name": "Valid"}]

    def test_record_download_history_prepends_with_utc_iso_timestamp_and_persists_atomically(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        history_file = tmp_path / "history.json"
        monkeypatch.setattr(config, "HISTORY_FILE", history_file)

        first = config.record_download_history(
            collection_name="  First Mix  ",
            output_format="MP3",
            bitrate="320k",
            downloaded=10,
            skipped=2,
            failed=1,
            output_dir=str(tmp_path / "First Mix"),
            cancelled=False,
        )
        second = config.record_download_history(
            collection_name="Second Album",
            output_format="FLAC",
            bitrate="320k",
            downloaded=-3,
            skipped=0,
            failed=4,
            output_dir=str(tmp_path / "Second Album"),
            cancelled=True,
        )

        # Verify UTC ISO timestamp on recorded entries
        for rec in (first, second):
            ts = datetime.fromisoformat(rec["timestamp"])
            assert ts.tzinfo == timezone.utc

        assert first["collection_name"] == "First Mix"
        assert first["output_format"] == "mp3"
        assert first["downloaded"] == 10
        assert second["downloaded"] == 0
        assert second["cancelled"] is True

        # Atomic persistence leaves no temp files behind
        assert history_file.is_file()
        assert list(tmp_path.glob(".history_*.tmp")) == []

        # Newest entry is prepended first
        loaded = config.load_history()
        assert len(loaded) == 2
        assert loaded[0] == second
        assert loaded[1] == first

    def test_record_download_history_caps_at_max_history_entries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        history_file = tmp_path / "history.json"
        monkeypatch.setattr(config, "HISTORY_FILE", history_file)

        total_added = config.MAX_HISTORY_ENTRIES + 5
        for idx in range(total_added):
            config.record_download_history(
                collection_name=f"Batch {idx}",
                output_format="mp3",
                bitrate="320k",
                downloaded=idx,
                skipped=0,
                failed=0,
            )

        loaded = config.load_history()
        assert len(loaded) == config.MAX_HISTORY_ENTRIES
        assert loaded[0]["collection_name"] == f"Batch {total_added - 1}"
        assert loaded[-1]["collection_name"] == "Batch 5"

    def test_clear_download_history_removes_file_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        history_file = tmp_path / "history.json"
        monkeypatch.setattr(config, "HISTORY_FILE", history_file)

        config.record_download_history(
            collection_name="To Clear",
            output_format="ogg",
            bitrate="192k",
            downloaded=3,
            skipped=1,
            failed=0,
        )
        assert history_file.is_file()
        assert len(config.load_history()) == 1

        config.clear_download_history()
        assert not history_file.exists()
        assert config.load_history() == []

        # Clearing when already absent is a clean no-op
        config.clear_download_history()
        assert config.load_history() == []
