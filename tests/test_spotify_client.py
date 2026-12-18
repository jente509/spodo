"""Unit tests for spotify_client.py — URL parsing, SSRF safety, auth cache, and embed scraping."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from spotipy.oauth2 import SpotifyOauthError

import spotify_client
from spotify_client import (
    SpotifyClient,
    _extract_embed_entity,
    _extract_release_date,
)


def _embed_html(payload: dict) -> str:
    """Wrap a Next.js __NEXT_DATA__ JSON payload in minimal embed HTML."""
    return f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></body></html>'


@pytest.fixture(autouse=True)
def isolate_spotify_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect Spotify cache files into tmp_path so tests never touch user files."""
    cache_path = tmp_path / ".spotify_cache"
    public_cache = tmp_path / ".spotify_public_cache"
    monkeypatch.setattr(spotify_client, "SPOTIFY_CACHE_PATH", str(cache_path))
    monkeypatch.setattr(spotify_client, "PUBLIC_CACHE_PATH", str(public_cache))
    return cache_path


class TestParseUrl:
    """Tests for SpotifyClient.parse_url() across valid and malicious inputs."""

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
                ("playlist", "37i9dQZF1DXcBWIGoYBM5M"),
            ),
            (
                "https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy?si=abcdef",
                ("album", "4aawyAB9vmqN3uQ7FjRGTy"),
            ),
            (
                "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
                ("track", "4cOdK2wGLETKBW3PvgPWqT"),
            ),
            (
                "https://open.spotify.com/intl-nl/track/4cOdK2wGLETKBW3PvgPWqT",
                ("track", "4cOdK2wGLETKBW3PvgPWqT"),
            ),
            (
                "https://open.spotify.com/embed/playlist/37i9dQZF1DXcBWIGoYBM5M",
                ("playlist", "37i9dQZF1DXcBWIGoYBM5M"),
            ),
            (
                "https://open.spotify.com/user/alice/playlist/37i9dQZF1DXcBWIGoYBM5M",
                ("playlist", "37i9dQZF1DXcBWIGoYBM5M"),
            ),
            (
                "https://play.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
                ("track", "4cOdK2wGLETKBW3PvgPWqT"),
            ),
            (
                "open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy",
                ("album", "4aawyAB9vmqN3uQ7FjRGTy"),
            ),
            (
                "spotify:track:4cOdK2wGLETKBW3PvgPWqT",
                ("track", "4cOdK2wGLETKBW3PvgPWqT"),
            ),
            (
                "spotify:user:alice:playlist:37i9dQZF1DXcBWIGoYBM5M",
                ("playlist", "37i9dQZF1DXcBWIGoYBM5M"),
            ),
        ],
    )
    def test_valid_spotify_urls_and_uris(self, url: str, expected: tuple[str, str]) -> None:
        assert SpotifyClient.parse_url(url) == expected

    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://evil.com/open.spotify.com/track/123",
            "https://open.spotify.com.evil.com/track/123",
            "http://127.0.0.1:8080?spotify.link",
            "ftp://open.spotify.com/track/123",
            "spotify:episode:1234567890",
            "https://open.spotify.com/artist/12345",
            "",
            "   ",
            None,
        ],
    )
    def test_rejects_untrusted_and_invalid_urls(self, bad_url: object) -> None:
        assert SpotifyClient.parse_url(bad_url) == (None, None)  # type: ignore[arg-type]


class TestShortlinkSsrfSecurity:
    """SSRF security tests for SpotifyClient._resolve_shortlink()."""

    @pytest.mark.parametrize(
        "malicious_url",
        [
            "http://127.0.0.1:8080/?spotify.link",
            "ftp://spotify.link/abc",
            "http://evil-spotify.link/abc",
            "http://localhost/spoti.fi/abc",
        ],
    )
    def test_refuses_non_shortlink_or_non_http_without_network_call(
        self, malicious_url: str
    ) -> None:
        mock_session = MagicMock(spec=requests.Session)
        result = SpotifyClient._resolve_shortlink(malicious_url, session=mock_session)
        assert result == malicious_url
        mock_session.get.assert_not_called()
        mock_session.head.assert_not_called()

    def test_resolves_legitimate_shortlink_to_spotify_host(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.url = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=123"
        mock_session.get.return_value = mock_resp

        result = SpotifyClient._resolve_shortlink(
            "https://spotify.link/abc", session=mock_session
        )
        assert result == "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=123"
        mock_session.get.assert_called_once_with(
            "https://spotify.link/abc", allow_redirects=True, timeout=10
        )

    def test_ignores_redirect_to_untrusted_destination(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.url = "http://169.254.169.254/latest/meta-data/"
        mock_session.get.return_value = mock_resp

        original = "https://spoti.fi/xyz"
        result = SpotifyClient._resolve_shortlink(original, session=mock_session)
        assert result == original


class TestTryRestoreSessionCacheSafety:
    """Tests ensuring try_restore_session() preserves cache on transient network errors."""

    def test_deletes_cache_on_spotify_oauth_error(
        self, isolate_spotify_caches: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        isolate_spotify_caches.write_text('{"access_token": "stale"}', encoding="utf-8")
        client = SpotifyClient(client_id="real_id", client_secret="real_secret")

        fake_oauth = MagicMock()
        fake_oauth.get_cached_token.side_effect = SpotifyOauthError("invalid_grant")
        monkeypatch.setattr(client, "_build_oauth", lambda open_browser=False: fake_oauth)

        assert client.try_restore_session() is False
        assert not isolate_spotify_caches.exists()

    def test_deletes_cache_on_corrupt_json(
        self, isolate_spotify_caches: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        isolate_spotify_caches.write_text("{corrupt", encoding="utf-8")
        client = SpotifyClient(client_id="real_id", client_secret="real_secret")

        fake_oauth = MagicMock()
        fake_oauth.get_cached_token.side_effect = json.JSONDecodeError("bad", "{corrupt", 1)
        monkeypatch.setattr(client, "_build_oauth", lambda open_browser=False: fake_oauth)

        assert client.try_restore_session() is False
        assert not isolate_spotify_caches.exists()

    def test_preserves_cache_on_connection_error(
        self, isolate_spotify_caches: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        isolate_spotify_caches.write_text('{"access_token": "valid"}', encoding="utf-8")
        client = SpotifyClient(client_id="real_id", client_secret="real_secret")

        fake_oauth = MagicMock()
        fake_oauth.get_cached_token.return_value = {"access_token": "valid"}
        monkeypatch.setattr(client, "_build_oauth", lambda open_browser=False: fake_oauth)

        fake_sp = MagicMock()
        fake_sp.current_user.side_effect = requests.ConnectionError("offline")
        monkeypatch.setattr(spotify_client.spotipy, "Spotify", lambda **kwargs: fake_sp)

        assert client.try_restore_session() is False
        assert isolate_spotify_caches.is_file()

    def test_restores_session_successfully(
        self, isolate_spotify_caches: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        isolate_spotify_caches.write_text('{"access_token": "valid"}', encoding="utf-8")
        client = SpotifyClient(client_id="real_id", client_secret="real_secret")

        fake_oauth = MagicMock()
        fake_oauth.get_cached_token.return_value = {"access_token": "valid"}
        monkeypatch.setattr(client, "_build_oauth", lambda open_browser=False: fake_oauth)

        fake_sp = MagicMock()
        fake_sp.current_user.return_value = {"id": "u1", "display_name": "Alice"}
        monkeypatch.setattr(spotify_client.spotipy, "Spotify", lambda **kwargs: fake_sp)

        assert client.try_restore_session() is True
        assert client.is_authenticated() is True
        assert client.get_display_name() == "Alice"
        assert isolate_spotify_caches.is_file()


class TestTrackDictNormalization:
    """Tests for SpotifyClient._track_dict() metadata extraction and filtering."""

    def test_extracts_rich_metadata(self) -> None:
        raw = {
            "id": "trk123",
            "type": "track",
            "name": "Starlight",
            "artists": [{"name": "Muse"}],
            "album": {
                "name": "Black Holes and Revelations",
                "artists": [{"name": "Muse"}],
                "images": [{"url": "https://i.scdn.co/image/cover123"}],
                "release_date": "2006-07-03",
                "total_tracks": 11,
            },
            "duration_ms": 240_000,
            "track_number": 2,
            "disc_number": 1,
            "external_ids": {"isrc": "GBAHT0600002"},
            "external_urls": {"spotify": "https://open.spotify.com/track/trk123"},
        }
        td = SpotifyClient._track_dict(raw)
        assert td["id"] == "trk123"
        assert td["name"] == "Starlight"
        assert td["artists"] == "Muse"
        assert td["album"] == "Black Holes and Revelations"
        assert td["album_artist"] == "Muse"
        assert td["disc_number"] == 1
        assert td["total_tracks"] == 11
        assert td["track_number"] == 2
        assert td["isrc"] == "GBAHT0600002"
        assert td["cover_url"] == "https://i.scdn.co/image/cover123"
        assert td["album_art"] == "https://i.scdn.co/image/cover123"
        assert td["release_date"] == "2006-07-03"

    def test_missing_artists_uses_english_unknown_never_dutch(self) -> None:
        td = SpotifyClient._track_dict({"id": "t1", "name": "Mystery", "artists": []})
        assert td["artists"] == "Unknown"
        assert td["artists"] != "Onbekend"

    def test_skips_podcast_episodes(self) -> None:
        assert (
            SpotifyClient._track_dict(
                {"id": "ep1", "type": "episode", "name": "Podcast Ep 1"}
            )
            == {}
        )
        assert (
            SpotifyClient._track_dict(
                {"id": "ep2", "uri": "spotify:episode:ep2", "name": "Podcast Ep 2"}
            )
            == {}
        )


class TestEmbedJsonParsing:
    """Tests for release date parsing, null-safe Next.js embed extraction, and scraping."""

    def test_extract_release_date(self) -> None:
        assert _extract_release_date({"isoString": "2023-05-12T00:00:00Z"}) == "2023-05-12"
        assert _extract_release_date({"year": 2021, "month": 7, "day": 3}) == "2021-07-03"
        assert _extract_release_date({"year": 2020, "month": 4}) == "2020-04"
        assert _extract_release_date({"year": 1999}) == "1999"
        assert _extract_release_date("2018-09-01T10:00:00Z") == "2018-09-01"
        assert _extract_release_date(None) == ""
        assert _extract_release_date({}) == ""

    @pytest.mark.parametrize(
        "payload",
        [
            {"props": {"pageProps": {"state": None}}},
            {"props": {"pageProps": {"state": {"data": None}}}},
            {"props": {"pageProps": None}},
            {"props": None},
        ],
    )
    def test_extract_embed_entity_is_null_safe(self, payload: dict) -> None:
        assert _extract_embed_entity(_embed_html(payload)) == {}

    def test_scrape_playlist_embed_warns_at_100_tracks_and_keeps_album_empty(self) -> None:
        client = SpotifyClient()
        track_list = [
            {
                "uri": f"spotify:track:trk{i:03d}",
                "title": f"Song {i}",
                "subtitle": f"Artist {i}",
                "duration": 180_000,
            }
            for i in range(100)
        ]
        # Include an episode that should be filtered out
        track_list.append(
            {
                "uri": "spotify:episode:ep999",
                "title": "Podcast Episode",
                "subtitle": "Host",
                "duration": 600_000,
            }
        )
        html = _embed_html(
            {
                "props": {
                    "pageProps": {
                        "state": {
                            "data": {
                                "entity": {
                                    "name": "Top 100 Hits",
                                    "coverArt": {
                                        "sources": [{"url": "https://img.example/pl.jpg"}]
                                    },
                                    "trackList": track_list,
                                }
                            }
                        }
                    }
                }
            }
        )
        mock_resp = MagicMock()
        mock_resp.text = html
        mock_resp.raise_for_status.return_value = None
        client._session = MagicMock()
        client._session.get.return_value = mock_resp

        playlist_name, tracks = client._scrape_playlist_embed("pl123")
        assert playlist_name == "Top 100 Hits"
        assert len(tracks) == 100
        assert client.last_fetch_warning is not None
        assert "100" in client.last_fetch_warning
        # Album tag must NOT be polluted with the playlist name
        assert all(t["album"] == "" for t in tracks)
        assert all(t["album"] != "Top 100 Hits" for t in tracks)

    def test_scrape_album_raises_on_zero_tracks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Block spotify_scraper so _scrape_album deterministically exercises the embed path
        failing_module = types.ModuleType("spotify_scraper")

        class _FailingScraper:
            def __enter__(self) -> _FailingScraper:
                raise RuntimeError("scraper disabled in unit test")

            def __exit__(self, *args: object) -> None:
                return None

        failing_module.SpotifyClient = _FailingScraper  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "spotify_scraper", failing_module)

        client = SpotifyClient()
        html = _embed_html(
            {
                "props": {
                    "pageProps": {
                        "state": {
                            "data": {
                                "entity": {
                                    "name": "Empty Album",
                                    "trackList": [],
                                }
                            }
                        }
                    }
                }
            }
        )
        mock_resp = MagicMock()
        mock_resp.text = html
        mock_resp.raise_for_status.return_value = None
        client._session = MagicMock()
        client._session.get.return_value = mock_resp

        with pytest.raises(ValueError, match="No tracks found in album"):
            client._scrape_album("alb_empty")
