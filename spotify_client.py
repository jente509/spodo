"""
Spodo - Spotify Client.
Manages authentication (public ClientCredentials + user OAuth) and metadata
retrieval via the Spotify Web API with scraper and embed fallbacks.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
from collections.abc import Callable
from typing import Any

import requests
import spotipy
from spotipy.cache_handler import CacheFileHandler, MemoryCacheHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth, SpotifyOauthError

from config import (
    DEFAULT_REDIRECT_URI,
    PUBLIC_CACHE_PATH,
    SPOTIFY_CACHE_PATH,
    is_placeholder_credential,
)

logger = logging.getLogger("spodo.spotify")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_ALLOWED_SHORTLINK_HOSTS = frozenset({"spotify.link", "spoti.fi"})
_ALLOWED_SPOTIFY_HOSTS = frozenset({"open.spotify.com", "play.spotify.com"})
_SPOTIFY_ID_RE = re.compile(r"^[a-zA-Z0-9]+$")
_INTL_SEGMENT_RE = re.compile(r"^intl-[a-zA-Z-]+$")
_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
_URI_STANDARD_RE = re.compile(r"^spotify:(track|album|playlist):([a-zA-Z0-9]+)$")
_URI_USER_PLAYLIST_RE = re.compile(
    r"^spotify:user:[^:]+:(playlist):([a-zA-Z0-9]+)$"
)


def _create_http_session() -> requests.Session:
    """Create a pooled HTTP session with a standard desktop User-Agent."""
    session = requests.Session()
    session.headers.update({"User-Agent": _USER_AGENT})
    return session


_SHARED_SESSION = _create_http_session()


def _safe_int(value: Any, default: int = 0) -> int:
    """Safely coerce a value to int, returning *default* on failure."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_release_date(raw: Any) -> str:
    """Normalize a release date from API string or Next.js embed dict."""
    if isinstance(raw, dict):
        iso = raw.get("isoString") or raw.get("date")
        if isinstance(iso, str) and iso.strip():
            return iso.strip()[:10]
        year = raw.get("year")
        if year is not None:
            year_str = str(year).strip()
            month = raw.get("month")
            day = raw.get("day")
            if month and day:
                return f"{year_str}-{_safe_int(month):02d}-{_safe_int(day):02d}"
            if month:
                return f"{year_str}-{_safe_int(month):02d}"
            return year_str
        return ""
    if isinstance(raw, str):
        return raw.strip()[:10]
    return ""


def _extract_embed_entity(html: str) -> dict:
    """Extract the Next.js embed entity dictionary from Spotify embed HTML."""
    match = _NEXT_DATA_RE.search(html or "")
    if not match:
        return {}
    try:
        data = json.loads(match.group(1))
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    props = data.get("props") if isinstance(data.get("props"), dict) else {}
    page_props = (
        props.get("pageProps") if isinstance(props.get("pageProps"), dict) else {}
    )
    state = (
        page_props.get("state") if isinstance(page_props.get("state"), dict) else {}
    )
    state_data = state.get("data") if isinstance(state.get("data"), dict) else {}
    entity = state_data.get("entity")
    return entity if isinstance(entity, dict) else {}


def _extract_embed_cover_art(entity: dict) -> str:
    """Extract cover image URL from a Spotify embed entity."""
    cover_art_obj = entity.get("coverArt")
    if isinstance(cover_art_obj, dict):
        sources = cover_art_obj.get("sources") or []
        if sources and isinstance(sources[0], dict) and sources[0].get("url"):
            return str(sources[0]["url"])

    visual_obj = entity.get("visualIdentity")
    if isinstance(visual_obj, dict):
        images = visual_obj.get("image") or []
        if images and isinstance(images[0], dict) and images[0].get("url"):
            return str(images[0]["url"])
    return ""


class SpotifyClient:
    """Wrapper around spotipy supporting both public API, user OAuth, and embed fallbacks."""

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        redirect_uri: str = DEFAULT_REDIRECT_URI,
    ):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.redirect_uri = (redirect_uri or DEFAULT_REDIRECT_URI).strip()
        self._session = _create_http_session()
        self.sp: spotipy.Spotify | None = None
        self.user_info: dict | None = None
        self.last_fetch_warning: str | None = None
        self._init_public()

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def _has_credentials(self) -> bool:
        return (
            not is_placeholder_credential(self.client_id)
            and not is_placeholder_credential(self.client_secret)
        )

    def _init_public(self) -> None:
        """Initialize public mode (ClientCredentials) without touching CWD .cache."""
        self.user_info = None
        if not self._has_credentials():
            self.sp = None
            return
        try:
            try:
                cache_handler = CacheFileHandler(cache_path=PUBLIC_CACHE_PATH)
            except Exception as cache_exc:
                logger.warning(
                    "Falling back to MemoryCacheHandler for public Spotify cache: %s",
                    cache_exc,
                )
                cache_handler = MemoryCacheHandler()

            auth_manager = SpotifyClientCredentials(
                client_id=self.client_id,
                client_secret=self.client_secret,
                cache_handler=cache_handler,
            )
            self.sp = spotipy.Spotify(
                auth_manager=auth_manager,
                requests_session=self._session,
                requests_timeout=20,
            )
        except Exception as exc:
            logger.warning("Failed to initialize public Spotify client: %s", exc)
            self.sp = None

    def _build_oauth(self, open_browser: bool = False) -> SpotifyOAuth:
        """Create a configured SpotifyOAuth manager using SPOTIFY_CACHE_PATH."""
        cache_handler = CacheFileHandler(cache_path=SPOTIFY_CACHE_PATH)
        return SpotifyOAuth(
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=self.redirect_uri or DEFAULT_REDIRECT_URI,
            scope="playlist-read-private playlist-read-collaborative user-library-read",
            cache_handler=cache_handler,
            open_browser=open_browser,
        )

    def authenticate_user(self) -> dict:
        """
        Start interactive OAuth flow (opens browser) and return user-info dict.
        Raises an exception if credentials are missing or the flow fails.
        """
        if not self._has_credentials():
            raise ValueError("Client ID and Client Secret are required to log in.")
        try:
            auth_manager = self._build_oauth(open_browser=True)
            sp = spotipy.Spotify(
                auth_manager=auth_manager,
                requests_session=self._session,
                requests_timeout=20,
            )
            user_info = sp.current_user()
            self.sp = sp
            self.user_info = user_info
            return self.user_info
        except Exception:
            self._init_public()
            raise

    def login_oauth(self) -> dict:
        """Backwards-compatible alias for authenticate_user()."""
        return self.authenticate_user()

    def try_restore_session(self) -> bool:
        """
        Attempt to reuse a previously cached OAuth token without opening a browser.
        Only deletes the token cache on OAuth/JSON corruption errors — never on
        transient network/offline failures.
        """
        if not self._has_credentials():
            return False
        if not os.path.isfile(SPOTIFY_CACHE_PATH):
            return False
        try:
            auth_manager = self._build_oauth(open_browser=False)
            token_info = auth_manager.get_cached_token()
            if token_info:
                sp = spotipy.Spotify(
                    auth_manager=auth_manager,
                    requests_session=self._session,
                    requests_timeout=20,
                )
                user_info = sp.current_user()
                self.sp = sp
                self.user_info = user_info
                return True
        except (SpotifyOauthError, json.JSONDecodeError) as exc:
            logger.warning(
                "Cached Spotify OAuth token is invalid or corrupt (%s); clearing cache.",
                exc,
            )
            try:
                os.remove(SPOTIFY_CACHE_PATH)
            except OSError:
                pass
            self._init_public()
        except Exception as exc:
            logger.warning(
                "Could not restore Spotify session (keeping cached token): %s",
                exc,
            )
            self._init_public()
        return False

    def logout(self) -> None:
        """Log out user, clear cached OAuth token, and revert to public mode."""
        self.user_info = None
        try:
            os.remove(SPOTIFY_CACHE_PATH)
        except OSError:
            pass
        self._init_public()

    def is_authenticated(self) -> bool:
        """Return True if a user is logged in via OAuth."""
        return self.user_info is not None

    def is_logged_in(self) -> bool:
        """Backwards-compatible alias for is_authenticated()."""
        return self.is_authenticated()

    def is_public_ready(self) -> bool:
        """Return True if the Spotipy client is initialized for API calls."""
        return self.sp is not None

    def get_display_name(self) -> str:
        """Return the logged-in user's display name or ID."""
        if isinstance(self.user_info, dict):
            return self.user_info.get("display_name") or self.user_info.get("id", "User")
        return ""

    # ------------------------------------------------------------------
    # URL Parsing & Shortlink Resolution (SSRF-safe)
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_shortlink(
        url: str, session: requests.Session | None = None
    ) -> str:
        """
        Safely follow official Spotify shortlinks (spotify.link / spoti.fi)
        to their open.spotify.com destination.
        """
        if not isinstance(url, str):
            return ""
        cleaned = url.strip()
        if not cleaned:
            return ""

        parsed = urllib.parse.urlparse(cleaned)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or host not in _ALLOWED_SHORTLINK_HOSTS:
            return cleaned

        http = session or _SHARED_SESSION
        try:
            resp = http.get(cleaned, allow_redirects=True, timeout=10)
            final_url = resp.url or ""
            final_parsed = urllib.parse.urlparse(final_url)
            final_host = (final_parsed.hostname or "").lower()
            if (
                final_parsed.scheme in ("http", "https")
                and final_host in _ALLOWED_SPOTIFY_HOSTS
            ):
                return final_url
            logger.warning(
                "Shortlink %s redirected to unexpected host %s; ignoring redirect.",
                cleaned,
                final_host,
            )
        except requests.RequestException as exc:
            logger.warning("Failed to resolve Spotify shortlink %s: %s", cleaned, exc)
        return cleaned

    @staticmethod
    def parse_url(url: str) -> tuple[str | None, str | None]:
        """
        Parse a Spotify URL or URI and return (content_type, content_id),
        or (None, None) if invalid or untrusted.
        """
        if not isinstance(url, str):
            return None, None
        cleaned = url.strip()
        if not cleaned:
            return None, None

        # Spotify URIs: spotify:<type>:<id> or spotify:user:<user>:playlist:<id>
        if cleaned.startswith("spotify:"):
            for pattern in (_URI_STANDARD_RE, _URI_USER_PLAYLIST_RE):
                match = pattern.match(cleaned)
                if match:
                    return match.group(1), match.group(2)
            return None, None

        # HTTP(S) URLs: strictly validate hostname
        candidate = cleaned
        parsed = urllib.parse.urlparse(candidate)
        if not parsed.scheme and candidate.lower().startswith(
            ("open.spotify.com/", "play.spotify.com/")
        ):
            parsed = urllib.parse.urlparse(f"https://{candidate}")

        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or host not in _ALLOWED_SPOTIFY_HOSTS:
            return None, None

        segments = [seg for seg in parsed.path.split("/") if seg]
        # Strip optional leading locale (/intl-xx/...), /embed/..., and /user/<name>/...
        while segments:
            head = segments[0]
            if _INTL_SEGMENT_RE.match(head) or head == "embed":
                segments.pop(0)
            elif head == "user" and len(segments) >= 2:
                segments = segments[2:]
            else:
                break

        if (
            len(segments) >= 2
            and segments[0] in ("track", "album", "playlist")
            and _SPOTIFY_ID_RE.match(segments[1])
        ):
            return segments[0], segments[1]

        return None, None

    # ------------------------------------------------------------------
    # Metadata Normalization & Pagination
    # ------------------------------------------------------------------

    @staticmethod
    def _track_dict(
        track: dict,
        album_name: str = "",
        album_art: str = "",
        release_date: str = "",
        album_artist: str = "",
        total_tracks: int = 0,
    ) -> dict:
        """Build a normalized track dictionary with rich metadata for tagging & matching."""
        if not track or not isinstance(track, dict) or not track.get("id"):
            return {}

        # Skip podcast episodes / non-music entries
        track_type = str(track.get("type") or "").lower()
        uri = str(track.get("uri") or "")
        if track_type == "episode" or uri.startswith("spotify:episode:"):
            return {}

        album_obj = track.get("album") if isinstance(track.get("album"), dict) else {}

        art_url = album_art
        if not art_url:
            album_images = album_obj.get("images") or []
            if (
                isinstance(album_images, list)
                and album_images
                and isinstance(album_images[0], dict)
            ):
                art_url = str(album_images[0].get("url") or "")

        raw_name = track.get("name")
        name = (
            raw_name.strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else "Unknown"
        )

        artists_list = [
            a["name"].strip()
            for a in (track.get("artists") or [])
            if isinstance(a, dict)
            and isinstance(a.get("name"), str)
            and a["name"].strip()
        ]
        artists = ", ".join(artists_list) if artists_list else "Unknown"

        resolved_album_artist = album_artist
        if not resolved_album_artist:
            alb_artists = [
                a["name"].strip()
                for a in (album_obj.get("artists") or [])
                if isinstance(a, dict)
                and isinstance(a.get("name"), str)
                and a["name"].strip()
            ]
            resolved_album_artist = ", ".join(alb_artists)

        album = album_name or album_obj.get("name") or ""
        if not isinstance(album, str):
            album = str(album)

        track_id = str(track.get("id") or "")
        external_urls = track.get("external_urls")
        spotify_url = (
            str(external_urls.get("spotify") or "")
            if isinstance(external_urls, dict)
            else ""
        )
        if not spotify_url and track_id:
            spotify_url = f"https://open.spotify.com/track/{track_id}"

        external_ids = track.get("external_ids")
        isrc = ""
        if isinstance(external_ids, dict) and isinstance(external_ids.get("isrc"), str):
            isrc = external_ids["isrc"].strip()

        resolved_release = _extract_release_date(
            release_date or album_obj.get("release_date") or ""
        )
        resolved_total = _safe_int(
            total_tracks or album_obj.get("total_tracks"), 0
        )

        return {
            "id": track_id,
            "name": name,
            "artists": artists,
            "album": album,
            "album_artist": resolved_album_artist,
            "album_art": art_url,
            "cover_url": art_url,
            "uri": uri or (f"spotify:track:{track_id}" if track_id else ""),
            "url": spotify_url,
            "duration_ms": _safe_int(track.get("duration_ms"), 0),
            "track_number": _safe_int(track.get("track_number"), 0),
            "total_tracks": resolved_total,
            "disc_number": _safe_int(track.get("disc_number"), 0),
            "release_date": resolved_release,
            "isrc": isrc,
        }

    def _paginate(
        self, page: dict | None, extract_track: Callable[[Any], dict]
    ) -> list[dict]:
        """Paginate through a Spotify API result set safely."""
        tracks: list[dict] = []
        current = page
        while current and isinstance(current, dict):
            for item in current.get("items") or []:
                td = extract_track(item)
                if td:
                    tracks.append(td)
            current = self.sp.next(current) if (self.sp and current.get("next")) else None
        return tracks

    # ------------------------------------------------------------------
    # Web Scraper & Embed Fallback Helpers
    # ------------------------------------------------------------------

    def _scrape_playlist(self, playlist_id: str) -> tuple[str, list[dict]]:
        """Fetch playlist tracks via spotify_scraper or embed Next.js fallback."""
        try:
            from spotify_scraper import SpotifyClient as ScraperClient

            with ScraperClient() as client:
                playlist = client.get_playlist(playlist_id, max_tracks=None)
                name = getattr(playlist, "name", None) or "Playlist"
                tracks: list[dict] = []
                for item in getattr(playlist, "tracks", None) or []:
                    t = getattr(item, "track", None)
                    if not t or not getattr(t, "id", None):
                        continue
                    uri = getattr(t, "uri", "") or f"spotify:track:{t.id}"
                    if str(uri).startswith("spotify:episode:"):
                        continue
                    images = getattr(t, "images", None) or []
                    art_url = images[0].url if images else ""
                    album_obj = getattr(t, "album", None)
                    if not art_url and album_obj and getattr(album_obj, "images", None):
                        art_url = album_obj.images[0].url
                    album_name = getattr(album_obj, "name", "") if album_obj else ""
                    t_artists = getattr(t, "artists", None) or []
                    artists = (
                        ", ".join(a.name for a in t_artists if getattr(a, "name", None))
                        if t_artists
                        else "Unknown"
                    ) or "Unknown"
                    tracks.append(
                        {
                            "id": t.id,
                            "name": getattr(t, "name", None) or "Unknown",
                            "artists": artists,
                            "album": album_name or "",
                            "album_artist": "",
                            "album_art": art_url,
                            "cover_url": art_url,
                            "uri": uri,
                            "url": f"https://open.spotify.com/track/{t.id}",
                            "duration_ms": _safe_int(getattr(t, "duration_ms", 0), 0),
                            "track_number": _safe_int(getattr(t, "track_number", 0), 0),
                            "total_tracks": 0,
                            "disc_number": _safe_int(getattr(t, "disc_number", 0), 0),
                            "release_date": _extract_release_date(
                                getattr(t, "release_date", "")
                            ),
                            "isrc": "",
                        }
                    )
                if tracks:
                    return name, tracks
        except Exception as exc:
            logger.info(
                "spotify_scraper playlist fallback failed for %s (%s); trying embed.",
                playlist_id,
                exc,
            )

        return self._scrape_playlist_embed(playlist_id)

    def _scrape_playlist_embed(self, playlist_id: str) -> tuple[str, list[dict]]:
        """Direct extraction via Spotify Embed Next.js payload."""
        url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
        resp = self._session.get(url, timeout=15)
        resp.raise_for_status()
        entity = _extract_embed_entity(resp.text)
        if not entity:
            raise ValueError(
                f"Could not fetch playlist {playlist_id} (embed page unavailable)."
            )

        name = entity.get("name") or entity.get("title") or "Playlist"
        cover_art = _extract_embed_cover_art(entity)

        tracks: list[dict] = []
        for item in entity.get("trackList") or []:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "")
            if (
                uri.startswith("spotify:episode:")
                or str(item.get("entityType") or "").lower() == "episode"
            ):
                continue
            tid = uri.split(":")[-1] if uri else str(item.get("uid") or "")
            title = (item.get("title") or "").strip() or "Unknown"
            subtitle = (item.get("subtitle") or "").replace("\u00a0", " ").strip()
            artists = subtitle or "Unknown"
            tracks.append(
                {
                    "id": tid,
                    "name": title,
                    "artists": artists,
                    # Do not pollute ID3 album tags with the playlist name
                    "album": "",
                    "album_artist": "",
                    "album_art": cover_art,
                    "cover_url": cover_art,
                    "uri": uri,
                    "url": f"https://open.spotify.com/track/{tid}" if tid else "",
                    "duration_ms": _safe_int(item.get("duration"), 0),
                    "track_number": len(tracks) + 1,
                    "total_tracks": 0,
                    "disc_number": 0,
                    "release_date": "",
                    "isrc": "",
                }
            )
        if not tracks:
            raise ValueError(f"No tracks found in playlist {playlist_id}.")
        if len(tracks) >= 100:
            self.last_fetch_warning = (
                "Spotify embed fallback returned 100 tracks; larger playlists may be "
                "truncated. Configure Spotify API credentials in Settings to fetch all tracks."
            )
            logger.warning(
                "Playlist %s returned %d tracks via embed fallback (may be truncated).",
                playlist_id,
                len(tracks),
            )
        return name, tracks

    def _scrape_album(self, album_id: str) -> tuple[str, list[dict]]:
        """Fetch album tracks via spotify_scraper or embed Next.js fallback."""
        try:
            from spotify_scraper import SpotifyClient as ScraperClient

            with ScraperClient() as client:
                album = client.get_album(album_id)
                album_name = getattr(album, "name", None) or "Album"
                images = getattr(album, "images", None) or []
                art_url = images[0].url if images else ""
                alb_release = _extract_release_date(getattr(album, "release_date", ""))
                alb_artists_raw = getattr(album, "artists", None) or []
                album_artist = ", ".join(
                    a.name for a in alb_artists_raw if getattr(a, "name", None)
                )
                raw_tracks = getattr(album, "tracks", None) or []
                total_tracks = len(raw_tracks)
                tracks: list[dict] = []
                for t in raw_tracks:
                    if not t or not getattr(t, "id", None):
                        continue
                    t_artists = getattr(t, "artists", None) or []
                    artists = (
                        ", ".join(
                            art.name for art in t_artists if getattr(art, "name", None)
                        )
                        if t_artists
                        else "Unknown"
                    ) or "Unknown"
                    tracks.append(
                        {
                            "id": t.id,
                            "name": getattr(t, "name", None) or "Unknown",
                            "artists": artists,
                            "album": album_name,
                            "album_artist": album_artist,
                            "album_art": art_url,
                            "cover_url": art_url,
                            "uri": getattr(t, "uri", "") or f"spotify:track:{t.id}",
                            "url": f"https://open.spotify.com/track/{t.id}",
                            "duration_ms": _safe_int(getattr(t, "duration_ms", 0), 0),
                            "track_number": _safe_int(
                                getattr(t, "track_number", 0), len(tracks) + 1
                            ),
                            "total_tracks": total_tracks,
                            "disc_number": _safe_int(getattr(t, "disc_number", 0), 0),
                            "release_date": alb_release,
                            "isrc": "",
                        }
                    )
                if tracks:
                    return album_name, tracks
        except Exception as exc:
            logger.info(
                "spotify_scraper album fallback failed for %s (%s); trying embed.",
                album_id,
                exc,
            )

        url = f"https://open.spotify.com/embed/album/{album_id}"
        resp = self._session.get(url, timeout=15)
        resp.raise_for_status()
        entity = _extract_embed_entity(resp.text)
        if not entity:
            raise ValueError(f"Could not fetch album {album_id}.")

        album_name = entity.get("name") or entity.get("title") or "Album"
        cover_art = _extract_embed_cover_art(entity)
        release_date = _extract_release_date(entity.get("releaseDate"))
        alb_artists = [
            a.get("name").strip()
            for a in (entity.get("artists") or [])
            if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
        ]
        album_artist = ", ".join(alb_artists)

        raw_list = [i for i in (entity.get("trackList") or []) if isinstance(i, dict)]
        total_tracks = len(raw_list)
        tracks = []
        for item in raw_list:
            uri = str(item.get("uri") or "")
            if uri.startswith("spotify:episode:"):
                continue
            tid = uri.split(":")[-1] if uri else str(item.get("uid") or "")
            title = (item.get("title") or "").strip() or "Unknown"
            subtitle = (item.get("subtitle") or "").replace("\u00a0", " ").strip()
            artists = subtitle or album_artist or "Unknown"
            tracks.append(
                {
                    "id": tid,
                    "name": title,
                    "artists": artists,
                    "album": album_name,
                    "album_artist": album_artist,
                    "album_art": cover_art,
                    "cover_url": cover_art,
                    "uri": uri,
                    "url": f"https://open.spotify.com/track/{tid}" if tid else "",
                    "duration_ms": _safe_int(item.get("duration"), 0),
                    "track_number": len(tracks) + 1,
                    "total_tracks": total_tracks,
                    "disc_number": 0,
                    "release_date": release_date,
                    "isrc": "",
                }
            )
        if not tracks:
            raise ValueError(f"No tracks found in album {album_id}.")
        return album_name, tracks

    def _scrape_track(self, track_id: str) -> tuple[str, list[dict]]:
        """Fetch single-track metadata via spotify_scraper or embed Next.js fallback."""
        try:
            from spotify_scraper import SpotifyClient as ScraperClient

            with ScraperClient() as client:
                t = client.get_track(track_id)
                images = getattr(t, "images", None) or []
                art_url = images[0].url if images else ""
                album_obj = getattr(t, "album", None)
                if not art_url and album_obj and getattr(album_obj, "images", None):
                    art_url = album_obj.images[0].url
                album_name = getattr(album_obj, "name", "") if album_obj else ""
                t_artists = getattr(t, "artists", None) or []
                artists = (
                    ", ".join(
                        art.name for art in t_artists if getattr(art, "name", None)
                    )
                    if t_artists
                    else "Unknown"
                ) or "Unknown"
                name = getattr(t, "name", None) or "Unknown"
                td = {
                    "id": getattr(t, "id", None) or track_id,
                    "name": name,
                    "artists": artists,
                    "album": album_name or "",
                    "album_artist": "",
                    "album_art": art_url,
                    "cover_url": art_url,
                    "uri": getattr(t, "uri", "") or f"spotify:track:{track_id}",
                    "url": f"https://open.spotify.com/track/{track_id}",
                    "duration_ms": _safe_int(getattr(t, "duration_ms", 0), 0),
                    "track_number": _safe_int(getattr(t, "track_number", 0), 0),
                    "total_tracks": 0,
                    "disc_number": _safe_int(getattr(t, "disc_number", 0), 0),
                    "release_date": _extract_release_date(
                        getattr(t, "release_date", "")
                    ),
                    "isrc": "",
                }
                return f"{artists} - {name}", [td]
        except Exception as exc:
            logger.info(
                "spotify_scraper track fallback failed for %s (%s); trying embed.",
                track_id,
                exc,
            )

        url = f"https://open.spotify.com/embed/track/{track_id}"
        resp = self._session.get(url, timeout=15)
        resp.raise_for_status()
        entity = _extract_embed_entity(resp.text)
        if not entity:
            raise ValueError(f"Could not fetch track {track_id}.")

        title = (entity.get("name") or entity.get("title") or "").strip() or "Unknown"
        artists_list = [
            a.get("name").strip()
            for a in (entity.get("artists") or [])
            if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
        ]
        artists = ", ".join(artists_list) if artists_list else "Unknown"
        cover_art = _extract_embed_cover_art(entity)
        release_date = _extract_release_date(entity.get("releaseDate"))
        td = {
            "id": track_id,
            "name": title,
            "artists": artists,
            "album": "",
            "album_artist": "",
            "album_art": cover_art,
            "cover_url": cover_art,
            "uri": f"spotify:track:{track_id}",
            "url": f"https://open.spotify.com/track/{track_id}",
            "duration_ms": _safe_int(entity.get("duration"), 0),
            "track_number": 1,
            "total_tracks": 0,
            "disc_number": 0,
            "release_date": release_date,
            "isrc": "",
        }
        return f"{artists} - {title}", [td]

    # ------------------------------------------------------------------
    # Public Fetch Methods
    # ------------------------------------------------------------------

    def get_playlist_tracks(self, playlist_id: str) -> tuple[str, list[dict]]:
        """Fetch all tracks in a playlist with pagination and automatic fallback."""
        self.last_fetch_warning = None
        api_auth_error: int | None = None

        if self.sp:
            try:
                result = self.sp.playlist(playlist_id) or {}
                name = result.get("name") or "Playlist"
                tracks_obj = result.get("tracks")
                if not tracks_obj:
                    tracks_obj = self.sp.playlist_items(
                        playlist_id, additional_types=("track",)
                    )
                tracks = self._paginate(
                    tracks_obj,
                    lambda item: self._track_dict(
                        (item.get("item") or item.get("track") or item)
                        if isinstance(item, dict)
                        else {},
                        "",
                    ),
                )
                if tracks:
                    return name, tracks
            except SpotifyException as exc:
                api_auth_error = getattr(exc, "http_status", None)
                logger.warning(
                    "Spotify API failed for playlist %s (HTTP %s): %s. Falling back to public scrape.",
                    playlist_id,
                    api_auth_error,
                    exc,
                )
            except Exception as exc:
                logger.warning(
                    "Spotify API failed for playlist %s: %s. Falling back to public scrape.",
                    playlist_id,
                    exc,
                )

        try:
            return self._scrape_playlist(playlist_id)
        except Exception as scrape_exc:
            if api_auth_error in (401, 403):
                raise PermissionError(
                    "This playlist appears to be private or restricted (Spotify API "
                    f"returned HTTP {api_auth_error}) and public scraping also failed. "
                    "Log in with Spotify or make the playlist public."
                ) from scrape_exc
            raise

    def get_album_tracks(self, album_id: str) -> tuple[str, list[dict]]:
        """Fetch all tracks in an album with automatic fallback."""
        self.last_fetch_warning = None
        if self.sp:
            try:
                album = self.sp.album(album_id) or {}
                album_name = album.get("name") or "Album"
                album_images = album.get("images") or []
                album_art = (
                    str(album_images[0].get("url") or "")
                    if album_images and isinstance(album_images[0], dict)
                    else ""
                )
                album_release = _extract_release_date(album.get("release_date"))
                alb_artists = [
                    a["name"].strip()
                    for a in (album.get("artists") or [])
                    if isinstance(a, dict)
                    and isinstance(a.get("name"), str)
                    and a["name"].strip()
                ]
                album_artist = ", ".join(alb_artists)
                total_tracks = _safe_int(album.get("total_tracks"), 0)
                tracks_obj = album.get("tracks") or album.get("items")
                tracks = self._paginate(
                    tracks_obj,
                    lambda item: self._track_dict(
                        (item.get("item") or item.get("track") or item)
                        if isinstance(item, dict)
                        else {},
                        album_name=album_name,
                        album_art=album_art,
                        release_date=album_release,
                        album_artist=album_artist,
                        total_tracks=total_tracks,
                    ),
                )
                if tracks:
                    return album_name, tracks
            except Exception as exc:
                logger.warning(
                    "Spotify API failed for album %s: %s. Falling back to public scrape.",
                    album_id,
                    exc,
                )

        return self._scrape_album(album_id)

    def get_track(self, track_id: str) -> tuple[str, list[dict]]:
        """Fetch metadata for a single track with automatic fallback."""
        self.last_fetch_warning = None
        if self.sp:
            try:
                track = self.sp.track(track_id)
                td = self._track_dict(track or {})
                if td:
                    title = f"{td['artists']} - {td['name']}"
                    return title, [td]
            except Exception as exc:
                logger.warning(
                    "Spotify API failed for track %s: %s. Falling back to public scrape.",
                    track_id,
                    exc,
                )

        return self._scrape_track(track_id)

    def get_liked_songs(self) -> tuple[str, list[dict]]:
        """Fetch the logged-in user's Liked Songs."""
        self.last_fetch_warning = None
        if not self.is_authenticated() or not self.sp:
            raise PermissionError("You must be logged in to fetch Liked Songs.")
        try:
            page = self.sp.current_user_saved_tracks(limit=50)
            tracks = self._paginate(
                page,
                lambda item: self._track_dict(
                    (item.get("item") or item.get("track") or item)
                    if isinstance(item, dict)
                    else {},
                    "",
                ),
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not fetch Liked Songs via Spotify API: {exc}\n"
                "Check your internet connection or log in again."
            ) from exc
        return "Liked Songs", tracks

    def get_user_playlists(self) -> list[dict]:
        """Fetch all playlists owned by or followed by the logged-in user."""
        if not self.is_authenticated() or not self.sp:
            raise PermissionError("You must be logged in to fetch playlists.")
        playlists: list[dict] = []
        try:
            page = self.sp.current_user_playlists(limit=50)
            while page and isinstance(page, dict):
                for item in page.get("items") or []:
                    if not item or not isinstance(item, dict):
                        continue
                    owner_obj = item.get("owner") or {}
                    tracks_obj = item.get("tracks") or item.get("items") or {}
                    ext_urls = item.get("external_urls") or {}
                    playlists.append(
                        {
                            "id": item.get("id", ""),
                            "name": item.get("name") or "Playlist",
                            "owner": owner_obj.get("display_name", "")
                            if isinstance(owner_obj, dict)
                            else "",
                            "tracks_total": _safe_int(
                                tracks_obj.get("total", 0)
                                if isinstance(tracks_obj, dict)
                                else 0,
                                0,
                            ),
                            "url": ext_urls.get("spotify", "")
                            if isinstance(ext_urls, dict)
                            else "",
                        }
                    )
                page = self.sp.next(page) if page.get("next") else None
        except Exception as exc:
            raise RuntimeError(
                f"Could not fetch playlists via Spotify API: {exc}\n"
                "Check your internet connection or log in again."
            ) from exc
        return playlists

    def fetch_from_url(self, url: str) -> tuple[str, list[dict]]:
        """Fetch tracks from a Spotify URL, shortlink, or URI."""
        self.last_fetch_warning = None
        if not isinstance(url, str) or not url.strip():
            raise ValueError(
                "Invalid Spotify URL. Please use a link to a playlist, album, or track."
            )
        resolved_url = self._resolve_shortlink(url.strip(), session=self._session)
        content_type, content_id = self.parse_url(resolved_url)
        if content_type == "playlist" and content_id:
            return self.get_playlist_tracks(content_id)
        if content_type == "album" and content_id:
            return self.get_album_tracks(content_id)
        if content_type == "track" and content_id:
            return self.get_track(content_id)
        raise ValueError(
            "Invalid Spotify URL. Please use a link to a playlist, album, or track.\n"
            f"Received: {url}"
        )
