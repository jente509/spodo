"""
Spodo - English UI Strings Catalog.
"""

from __future__ import annotations

from typing import Any

_CURRENT_LANGUAGE = "en"

STRINGS: dict[str, str] = {
    # General / Top bar
    "app_title": "Spodo — Spotify Playlist Downloader",
    "public_mode": "Public Mode",
    "logged_in_as": "Logged in as {name}",
    "login_spotify": "🔑 Log in with Spotify",
    "logout": "Log out",
    "download_dir": "📁 Download Folder:",
    "not_set": "Not set",
    "change_dir": "Change folder",
    "open_folder": "📂 Open Folder",
    "info_btn": "ℹ️ Info",
    "about_title": "ℹ️  About Spodo",
    "close": "Close",
    "cancel_btn": "Cancel",

    # Input section
    "url_placeholder": "Paste a Spotify playlist, album, or track URL...",
    "paste_btn": "📋 Paste",
    "fetch_btn": "🔎 Fetch",
    "fetching": "⏳ Loading...",
    "my_playlists": "📋 My Playlists",
    "liked_songs": "❤️ Liked Songs",

    # Track list & Selection
    "filter_placeholder": "🔍 Filter tracks by title, artist, or album...",
    "clear_filter": "✕",
    "select_all": "✅ All",
    "deselect_all": "❌ None",
    "selected_status": "{selected} of {total} selected ({duration})",
    "selected_status_filtered": "{selected} of {total} selected ({visible} shown • {duration})",
    "select_title": "Sel",
    "header_title": "Title",
    "header_artist": "Artist",
    "header_album": "Album",
    "header_duration": "Duration",
    "header_status": "Status",
    "empty_hint": (
        "Paste a Spotify playlist, album, or track URL above\n"
        "and click 'Fetch' to get started!"
    ),
    "no_tracks_found": "No tracks found.",
    "no_matching_tracks": "No matching tracks for '{query}'.",

    # Bottom bar / Progress
    "download_btn": "⬇ Download Selection",
    "retry_failed_btn": "🔁 Retry Failed ({count})",
    "stop_btn": "⏹ Stop",
    "stopping": "⏹ Stopping...",
    "clear_log": "Clear log",
    "progress_downloaded": "{completed} / {total} downloaded",
    "progress_failed": " ({failed} failed)",

    # Confirmation dialogs
    "confirm_close_title": "Download in Progress",
    "confirm_close_message": (
        "A download is currently in progress.\n"
        "Stop the download and exit Spodo?"
    ),

    # Settings dialog
    "settings_title": "⚙  Spodo Settings",
    "settings_invalid_title": "Invalid Settings",
    "sec_spotify": "Spotify API Credentials",
    "sec_spotify_sub": "Create a free app on developer.spotify.com to enable user login.",
    "client_id": "Client ID:",
    "client_secret": "Client Secret:",
    "show_secret": "Show",
    "hide_secret": "Hide",
    "redirect_uri": "Redirect URI:",
    "sec_audio": "Format & Quality",
    "format_label": "Format:",
    "bitrate_label": "Bitrate:",
    "bitrate_lossless_note": "Lossless format — bitrate setting is not used.",
    "concurrent_label": "Concurrent downloads:",
    "concurrent_sub": "1 = Safest against bot blocks, 2-3 = Faster parallel downloads.",
    "export_m3u8_label": "Export .m3u8 playlist file",
    "export_m3u8_sub": "Saves an .m3u8 playlist file in the download folder for media players.",
    "sec_cookies": "🍪 YouTube Cookies (Anti-Bot Bypass)",
    "sec_cookies_sub": "Optional. Prevents YouTube 'Sign in to confirm you're not a bot' blocks.",
    "cookie_source": "Source:",
    "cookie_help": "❓ Help & Info",
    "sync_browser": "🔄 Sync from {browser}",
    "syncing": "⏳ Synchronizing...",
    "sync_saved": "✅ {count} cookies saved (works with browser open)",
    "sync_empty": "Click Sync to cache browser cookies locally.",
    "sync_fetching": "Fetching cookies...",
    "clear_cookies_btn": "🗑 Clear",
    "cookies_cleared": "Saved cookie cache cleared.",
    "cookie_path_placeholder": "Path to cookies.txt...",
    "browse": "📂 Browse...",
    "select_cookies_file": "Select cookies.txt file",
    "test_connection": "🔍 Test Connection",
    "testing_connection": "⏳ Testing...",
    "checking_connection": "Testing connection...",
    "sec_ui": "Appearance",
    "theme_label": "Theme:",
    "theme_dark": "Dark",
    "theme_light": "Light",
    "theme_system": "System",
    "save_settings": "💾  Save Settings",

    # Cookie Help dialog
    "help_dialog_title": "ℹ️  YouTube Cookies Guide",
    "help_dialog_heading": "🍪 How to Use YouTube Cookies?",
    "help_dialog_text": (
        "YouTube occasionally blocks automated downloads with a 'bot' challenge\n"
        "when downloading multiple songs in succession. Using cookies proves you\n"
        "are a genuine user.\n\n"
        "Note: Most downloads work fine with Source set to 'none'.\n\n"
        "Option 1: cookies.txt File (Recommended on Windows)\n"
        "• Install the browser extension 'Get cookies.txt LOCALLY'.\n"
        "• Visit youtube.com (while signed in) and export your cookies.\n"
        "• Select 'file' as Source in Spodo and browse for your cookies.txt file.\n\n"
        "Option 2: Browser Cookies (Firefox / macOS / Linux)\n"
        "• Select your browser from the dropdown menu.\n"
        "• Click 'Sync' to cache your cookies locally.\n"
        "• Note: Modern Chrome/Brave on Windows uses App-Bound Encryption\n"
        "  (DPAPI), so use Option 1 (cookies.txt) or 'none' instead."
    ),
    "understood": "Understood",

    # Login Help dialog
    "login_help_title": "Spotify Login Help",
    "open_settings_btn": "⚙ Open Settings",

    # Playlists picker dialog
    "choose_playlist_title": "📋 Choose a Playlist",
    "choose_playlist_heading": "My Spotify Playlists",
    "playlist_search_placeholder": "🔍 Search playlists by name or owner...",
    "playlist_no_matches": "No playlists match your search.",
    "playlist_load_btn": "Load",

    # Logs & Notifications
    "session_restored": "✅ Session restored as {name}",
    "check_ffmpeg": "🔍 Checking FFmpeg...",
    "ffmpeg_available": "✅ FFmpeg available.",
    "ffmpeg_missing": "⚠️ FFmpeg not found — downloads might fail.",
    "ffmpeg_downloading": "⏳ Installing FFmpeg... please wait, download in progress (~80 MB)",
    "music_dir_missing": "📁 No download folder set — click 'Change folder'.",
    "cookies_loaded_file": "🍪 YouTube cookies loaded: {name} ({count} cookies)",
    "cookies_file_missing": "⚠️ YouTube cookie file not found — check Settings.",
    "cookies_active_browser": "🍪 YouTube cookies active: {count} cookies from {browser}",
    "cookies_active_browser_none": "🍪 YouTube cookies linked to: {browser}",
    "enter_url_warn": "⚠️ Please enter a Spotify URL.",
    "clipboard_empty_warn": "⚠️ Clipboard is empty or contains non-text data.",
    "clipboard_no_url_warn": "⚠️ No Spotify URL detected in clipboard text.",
    "fetching_url_log": "🔍 Fetching URL: {url}",
    "tracks_loaded_log": "✅ Loaded {count} tracks from '{name}'",
    "fetch_error_log": "❌ Error fetching: {error}",
    "loading_playlists_log": "📋 Fetching playlists...",
    "playlists_found_log": "✅ Found {count} playlists.",
    "no_playlists_found_log": "ℹ️ No playlists found.",
    "playlist_error_log": "❌ Error: {error}",
    "loading_liked_log": "❤️ Fetching Liked Songs...",
    "liked_loaded_log": "✅ Loaded {count} Liked Songs.",
    "oauth_starting_log": "🔑 Starting Spotify OAuth login...",
    "login_ok": "✅ Logged in as {name}",
    "login_error_log": "❌ Login error: {error}",
    "dir_changed_log": "📁 Download folder changed to: {path}",
    "no_music_dir_warn": "⚠️ No download folder set yet.",
    "open_folder_error_log": "❌ Could not open folder: {error}",
    "select_dir_first_warn": "⚠️ Please select a download folder first via 'Change folder'.",
    "select_track_warn": "⚠️ Please select at least one track to download.",
    "retrying_failed_log": "🔁 Retrying {count} failed tracks...",
    "download_started_log": "⬇ Download started: {count} tracks from '{name}'",
    "already_exists_log": "   ⏭ Already exists — skipped",
    "converting_log": "   🔄 Converting to {format}...",
    "track_complete_log": "   ✅ Completed",
    "track_failed_log": "   ⚠️ Failed",
    "download_cancelled_log": "⛔ Download cancelled by user.",
    "download_complete_log": "✅ Done! {completed} succeeded, {failed} failed out of {total} tracks.",
    "download_stopped_log": "Download stopped. {completed} succeeded, {failed} failed out of {total} tracks.",
    "saved_in_log": "📁 Saved in: {path}",
    "select_folder_dialog": "Select music download folder",
    "settings_saved_log": "⚙️ Settings saved.",

    # Settings tabs (v2.0)
    "tab_audio_files": "Audio & Files",
    "tab_lyrics_tags": "Lyrics & Tags",
    "tab_youtube_auth": "YouTube Auth",
    "tab_spotify_theme": "Spotify & Theme",

    # Filename template & folder options (v2.0)
    "filename_template_label": "Filename template:",
    "filename_preview_label": "Preview:",
    "create_subfolder_label": "Create subfolder per playlist / album",
    "skip_existing_label": "Skip tracks that already exist",

    # Lyrics & metadata tags options (v2.0)
    "lyrics_section": "Synced Lyrics (LRCLIB)",
    "embed_lyrics_label": "Embed lyrics into audio metadata",
    "save_lrc_label": "Save synced .lrc sidecar file",
    "lyrics_hint": "Automatically fetches synced lyrics from LRCLIB when available.",
    "tags_summary_title": "Embedded Metadata Tags",
    "tags_summary_body": (
        "Title, Artists, Album, Album Artist, Track/Disc #, Release Date, "
        "ISRC, Cover Art, and Lyrics (when enabled) across MP3, FLAC, M4A, OGG, Opus, and WAV."
    ),

    # Header / Hero / Welcome / Toolbar (v2.0)
    "recent_btn": "🕒 Recent",
    "recent_empty": "No recent URLs yet.",
    "recent_clear": "Clear history",
    "export_csv_btn": "📄 Export CSV",
    "export_csv_done": "✅ Exported {count} tracks to CSV: {path}",
    "export_csv_title": "Export Tracklist as CSV",
    "hero_collection_meta": "{count} tracks • {duration}",
    "welcome_title": "Download Spotify Music in High Quality",
    "welcome_subtitle": (
        "Paste a Spotify playlist, album, or track URL above to load tracks, "
        "filter, and download with full metadata, cover art, and synced lyrics."
    ),
    "welcome_shortcuts_hint": "Shortcuts: Ctrl+V paste • Ctrl+F filter • Ctrl+A select all • Enter fetch",
    "welcome_paste_btn": "📋 Paste Spotify URL",

    # Collapsible activity log (v2.0)
    "log_show": "▸ Show Activity Log",
    "log_hide": "▾ Hide Activity Log",

    # Download summary banner (v2.0)
    "summary_title_done": "Download Complete",
    "summary_title_warn": "Download Finished with Issues",
    "summary_title_cancelled": "Download Stopped",
    "dismiss_btn": "✕",

    # Track context menu (v2.0)
    "ctx_download_single": "⬇ Download this track",
    "ctx_select_artist": "✅ Select all by this artist",
    "ctx_copy_title": "📋 Copy 'Artist - Title'",
    "ctx_copy_link": "🔗 Copy Spotify link",
    "ctx_open_spotify": "🌐 Open in Spotify",

    # Sort hints (v2.0)
    "sort_reset_hint": "Click column headers to sort (click again to toggle direction)",

    # Status filter & local scan (v2.1)
    "filter_status_all": "All",
    "filter_status_missing": "Missing",
    "filter_status_local": "Local",
    "filter_status_failed": "Failed",
    "select_missing": "✨ Missing",
    "local_scan_meta": "{local} local • {missing} new",

    # Batch URLs dialog (v2.1)
    "batch_btn": "📥 Batch",
    "batch_title": "Batch Import Spotify Links",
    "batch_subtitle": (
        "Paste multiple Spotify playlist, album, or track URLs (one per line). "
        "Tracks will be merged automatically with duplicates removed."
    ),
    "batch_paste_btn": "📋 Paste Clipboard",
    "batch_load_file_btn": "📄 Load .txt",
    "batch_fetch_btn": "⬇ Fetch All",
    "batch_no_urls": "No valid Spotify links found in the text.",
    "batch_fetching_log": "📥 Batch fetching {count} Spotify links...",
    "batch_done_log": "✅ Batch loaded {tracks} unique tracks from {sources} link(s).",

    # Download History & Stats dialog (v2.1)
    "history_btn_tip": "Download History & Stats",
    "history_title": "Download History & Statistics",
    "history_stat_sessions": "Sessions",
    "history_stat_downloaded": "Downloaded",
    "history_stat_skipped": "Skipped",
    "history_stat_failed": "Failed",
    "history_empty": "No completed downloads recorded yet.",
    "history_clear_btn": "Clear History",

    # Track Details dialog (v2.1)
    "ctx_track_details": "ℹ Track Details",
    "details_title": "Track Details",
    "details_local_yes": "💾 Already downloaded on disk",
    "details_local_no": "☁️ Not downloaded yet",
    "details_open_folder": "📂 Open Folder",

    # New Settings options (v2.1)
    "normalize_audio_label": "Normalize audio loudness (EBU R128)",
    "speed_limit_label": "Download speed limit:",
    "notify_complete_label": "Play subtle sound when download finishes",
    "speed_unlimited": "Unlimited",

    # Cross-format track upgrade (v2.2)
    "filter_status_upgrade": "Upgrade",
    "upgrade_btn": "⬆️ Upgrade ({count})",
    "select_upgradeable": "⬆️ Upgradeable",
    "upgrade_existing_label": "Upgrade existing lower-quality or other-format files",
    "replace_old_format_label": "Delete old format file after successful upgrade (keeps backup on failure)",
    "upgrade_started_log": "⬆️ Starting quality/format upgrade for {count} track(s)...",
    "local_scan_upgrade_meta": "{local} local • {upgradeable} upgradeable • {missing} new",
    "details_local_upgrade": "⬆️ Upgrade available ({reason})",
    "details_local_format": "Detected File",
}


def get_language() -> str:
    """Return active language code ('en'). Deprecated compatibility shim."""
    return _CURRENT_LANGUAGE


def set_language(_lang: str) -> None:
    """Deprecated no-op compatibility shim; Spodo is English-only."""
    global _CURRENT_LANGUAGE
    _CURRENT_LANGUAGE = "en"


def t(key: str, **kwargs: Any) -> str:
    """Look up a UI string by key and format with kwargs if provided."""
    text = STRINGS.get(key, key)
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return text
    return text
