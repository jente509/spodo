"""
Spodo v2.1 - Spotify Playlist, Album & Track Downloader.

Flagship desktop GUI built with CustomTkinter (Obsidian Dark & Crisp Snow Light).
All blocking I/O runs in daemon worker threads; UI updates are marshaled
exclusively onto the main thread via a thread-safe queue.
"""

from __future__ import annotations

import io
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

import customtkinter as ctk
import requests

from config import (
    DEFAULT_FILENAME_TEMPLATE,
    DEFAULT_REDIRECT_URI,
    FILENAME_TEMPLATES,
    LOSSLESS_FORMATS,
    SPEED_LIMIT_OPTIONS,
    SUPPORTED_BITRATES,
    SUPPORTED_BROWSERS,
    SUPPORTED_FORMATS,
    clear_download_history,
    has_valid_spotify_credentials,
    is_placeholder_credential,
    load_config,
    load_history,
    record_download_history,
    record_recent_url,
    save_config,
    setup_logging,
)
from downloader import (
    Downloader,
    clear_saved_cookies,
    ensure_ffmpeg,
    find_ffmpeg,
    get_saved_cookie_count,
    get_track_expected_path,
    scan_local_tracks,
    sync_browser_cookies,
    test_youtube_auth,
)
from i18n import t
from spotify_client import SpotifyClient
from ui_helpers import (
    build_summary_text,
    clamp_geometry,
    compute_download_progress,
    estimate_download_size_mb,
    export_tracks_csv,
    extract_all_spotify_urls,
    extract_spotify_url,
    filter_track_indices,
    filter_tracks_by_status,
    format_cookie_badge,
    format_duration,
    format_eta,
    format_filename_preview,
    format_local_audio_badge,
    format_quality_pill,
    format_size_estimate,
    format_total_duration,
    map_oauth_error,
    normalize_recent_urls,
    sort_track_indices,
    strip_ansi,
    summarize_history_stats,
    truncate_middle,
    validate_settings,
)

logger = logging.getLogger("spodo.ui")

APP_VERSION = "2.1.0"

# ------------------------------------------------------------------
# Refined Visual Palette — Obsidian Dark & Crisp Snow Light (Light, Dark)
# ------------------------------------------------------------------
ctk.set_default_color_theme("blue")

SPOTIFY_GREEN = "#1DB954"
SPOTIFY_GREEN_HOVER = "#1ed760"

CANVAS_BG = ("#f1f5f9", "#0b0f19")
CARD_BG = ("#ffffff", "#131a29")
CARD_BORDER = ("#e2e8f0", "#1f2a40")
ROW_BG = ("#ffffff", "#131a29")
ROW_ALT_BG = ("#f8fafc", "#0f1523")
ROW_HOVER_BG = ("#eef2ff", "#1b253a")
PILL_BG = ("#e2e8f0", "#1e293b")
PILL_HOVER = ("#cbd5e1", "#293548")
ACCENT = PILL_BG
ACCENT_HOVER = PILL_HOVER

TEXT_PRIMARY = ("#0f172a", "#f8fafc")
TEXT_SECONDARY = ("#475569", "#94a3b8")
TEXT_SUCCESS = ("#15803d", "#22c55e")
TEXT_WARNING = ("#b45309", "#f59e0b")
TEXT_ERROR = ("#b91c1c", "#ef4444")

LOG_BG = ("#f8fafc", "#070b14")
LOG_TEXT = ("#0f172a", "#cbd5e1")

BANNER_OK_BG = ("#f0fdf4", "#0d2818")
BANNER_OK_BORDER = ("#86efac", "#166534")
BANNER_WARN_BG = ("#fffbeb", "#2b1d08")
BANNER_WARN_BORDER = ("#fcd34d", "#854d0e")
BANNER_ERR_BG = ("#fef2f2", "#2c1114")
BANNER_ERR_BORDER = ("#fca5a5", "#991b1b")

MAX_LOG_LINES = 1500
FILTER_DEBOUNCE_MS = 130
UI_QUEUE_POLL_MS = 30
ETA_TICK_MS = 1000
MAX_HERO_COVER_BYTES = 5 * 1024 * 1024

_TRACK_STATUS_ICON: dict[str, str] = {
    "pending": "",
    "local": "💾",
    "upgrade": "⬆️",
    "downloading": "⏳",
    "done": "✅",
    "upgraded": "⬆️",
    "skipped": "⏭",
    "failed": "❌",
    "cancelled": "⏹",
}

_TREE_FIXED_WIDTHS: dict[str, int] = {
    "sel": 42,
    "num": 52,
    "duration": 84,
    "status": 58,
}
_TREE_TOTAL_FIXED_WIDTH = sum(_TREE_FIXED_WIDTHS.values())


def _format_history_timestamp(raw: str) -> str:
    """Format an ISO-8601 UTC timestamp into a clean local date/time string."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return "—"
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d  %H:%M")
    except ValueError:
        return cleaned[:16]


# ══════════════════════════════════════════════════════════════════
# Pillow Visual Helpers (Brand Icon & Rounded Cover Art)
# ══════════════════════════════════════════════════════════════════


def _create_app_icon() -> Any:
    """Create a crisp 64x64 rounded Spotify-green icon with 3 white soundwave bars."""
    try:
        from PIL import Image, ImageDraw, ImageTk
    except ImportError:
        return None
    try:
        scale = 4
        size = 64 * scale
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        pad = 4 * scale
        draw.rounded_rectangle(
            (pad, pad, size - pad, size - pad),
            radius=16 * scale,
            fill=(29, 185, 84, 255),
        )
        bar_w = 7 * scale
        gap = 6 * scale
        heights = (20 * scale, 34 * scale, 25 * scale)
        total_w = len(heights) * bar_w + (len(heights) - 1) * gap
        start_x = (size - total_w) // 2
        center_y = size // 2
        for idx, bar_h in enumerate(heights):
            x0 = start_x + idx * (bar_w + gap)
            y0 = center_y - bar_h // 2
            draw.rounded_rectangle(
                (x0, y0, x0 + bar_w, y0 + bar_h),
                radius=bar_w // 2,
                fill=(255, 255, 255, 255),
            )
        final_img = img.resize((64, 64), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(final_img)
    except Exception:
        logger.debug("Could not generate Spodo brand icon.", exc_info=True)
        return None


def _render_rounded_cover(raw_bytes: bytes, size: int = 72, radius: int = 12) -> Any:
    """Decode image bytes into a square, anti-aliased rounded-corner RGBA PIL Image."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            img = src.convert("RGBA")
        w, h = img.size
        if w <= 0 or h <= 0:
            return None
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))
        img = img.resize((size, size), Image.Resampling.LANCZOS)

        scale = 4
        mask = Image.new("L", (size * scale, size * scale), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle(
            (0, 0, size * scale - 1, size * scale - 1),
            radius=radius * scale,
            fill=255,
        )
        mask = mask.resize((size, size), Image.Resampling.LANCZOS)
        img.putalpha(mask)
        return img
    except Exception:
        logger.debug("Could not decode or round cover art.", exc_info=True)
        return None


# ══════════════════════════════════════════════════════════════════
# Base Modal Dialog
# ══════════════════════════════════════════════════════════════════


class BaseModalDialog(ctk.CTkToplevel):
    """
    Reusable modal dialog base class.

    Handles screen-clamped sizing, centering over the parent window,
    Escape-to-close, safe ``wait_visibility()`` + ``grab_set()``,
    nested modal grab restoration on close, and thread-safe ``ui_call()``.
    """

    def __init__(
        self,
        parent: ctk.CTk | ctk.CTkToplevel,
        title: str,
        width: int,
        height: int,
        *,
        resizable_x: bool = False,
        resizable_y: bool = False,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.configure(fg_color=CANVAS_BG)
        self._parent_window = parent
        self._on_close_callback = on_close
        self._closed = False

        self.title(title)
        self.resizable(resizable_x, resizable_y)
        self.transient(parent)

        screen_w = max(400, self.winfo_screenwidth())
        screen_h = max(300, self.winfo_screenheight())
        eff_w = min(width, max(360, screen_w - 60))
        eff_h = min(height, max(260, screen_h - 80))

        try:
            parent.update_idletasks()
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            pos_x = px + (pw - eff_w) // 2
            pos_y = py + (ph - eff_h) // 2
        except Exception:
            pos_x = (screen_w - eff_w) // 2
            pos_y = (screen_h - eff_h) // 2

        pos_x = max(0, min(pos_x, screen_w - eff_w))
        pos_y = max(0, min(pos_y, screen_h - eff_h))
        self.geometry(f"{eff_w}x{eff_h}+{pos_x}+{pos_y}")
        if resizable_y:
            self.minsize(eff_w, min(420, eff_h))

        self.protocol("WM_DELETE_WINDOW", self._close_dialog)
        self.bind("<Escape>", lambda _e: self._close_dialog())

    def _finalize_modal(self) -> None:
        """Show, safely grab input focus, and lift the dialog above its parent."""
        if self._closed:
            return
        try:
            self.update_idletasks()
            self.wait_visibility()
            self.grab_set()
            self.lift()
            self.focus_force()
        except Exception:
            logger.debug("Modal grab/focus setup skipped (dialog closed early).")

    def _resolve_app(self) -> SpodoApp | None:
        """Walk parent chain to find the root SpodoApp instance."""
        curr: Any = self._parent_window
        for _ in range(8):
            if curr is None:
                return None
            if hasattr(curr, "ui_call") and hasattr(curr, "_ui_queue"):
                return curr
            curr = getattr(curr, "_parent_window", getattr(curr, "master", None))
        return None

    def ui_call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """
        Schedule a callback on the main Tk thread via the root app's queue.

        Safe to call from any worker thread without touching Tk APIs.
        """
        app = self._resolve_app()
        if app is None:
            return

        def _guarded() -> None:
            if self._closed:
                return
            try:
                if not self.winfo_exists():
                    return
            except Exception:
                return
            func(*args, **kwargs)

        app.ui_call(_guarded)

    def _close_dialog(self) -> None:
        """Close the dialog cleanly and restore modal grab to any parent dialog."""
        if self._closed:
            return
        self._closed = True
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

        if self._on_close_callback is not None:
            try:
                self._on_close_callback()
            except Exception:
                logger.exception("Error in dialog close callback")

        if isinstance(self._parent_window, BaseModalDialog) and not self._parent_window._closed:
            try:
                if self._parent_window.winfo_exists():
                    self._parent_window.grab_set()
                    self._parent_window.lift()
                    self._parent_window.focus_force()
            except Exception:
                pass


# ══════════════════════════════════════════════════════════════════
# Cookie Help Dialog (nested inside SettingsDialog)
# ══════════════════════════════════════════════════════════════════


class CookieHelpDialog(BaseModalDialog):
    """Information dialog explaining YouTube cookie options."""

    def __init__(self, parent: BaseModalDialog) -> None:
        super().__init__(parent, t("help_dialog_title"), width=540, height=460)

        ctk.CTkLabel(
            self,
            text=t("help_dialog_heading"),
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_SUCCESS,
        ).pack(anchor="w", padx=18, pady=(16, 8))

        card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        card.pack(fill="both", expand=True, padx=18, pady=(0, 12))

        ctk.CTkLabel(
            card,
            text=t("help_dialog_text"),
            justify="left",
            anchor="nw",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
        ).pack(fill="both", expand=True, padx=16, pady=14)

        ctk.CTkButton(
            self,
            text=t("understood"),
            width=130,
            height=34,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._close_dialog,
        ).pack(pady=(0, 16))

        self._finalize_modal()


# ══════════════════════════════════════════════════════════════════
# Recent URLs History Dialog
# ══════════════════════════════════════════════════════════════════


class RecentUrlsDialog(BaseModalDialog):
    """Modal dialog listing recently fetched Spotify URLs for one-click reload."""

    def __init__(
        self,
        parent: SpodoApp,
        recent_urls: list[dict[str, Any]],
        on_select: Callable[[str], None],
        on_clear: Callable[[], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("recent_btn"),
            width=580,
            height=460,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )
        self._on_select = on_select
        self._on_clear = on_clear
        self._entries = normalize_recent_urls(recent_urls)

        top_row = ctk.CTkFrame(self, fg_color="transparent")
        top_row.pack(fill="x", padx=18, pady=(14, 8))

        ctk.CTkLabel(
            top_row,
            text=t("recent_btn"),
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        self._scroll.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self._scroll.grid_columnconfigure(0, weight=1)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(0, 14))

        self._clear_btn = ctk.CTkButton(
            footer,
            text=t("recent_clear"),
            width=120,
            height=32,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_ERROR,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._handle_clear,
        )
        self._clear_btn.pack(side="left")

        ctk.CTkButton(
            footer,
            text=t("close"),
            width=96,
            height=32,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._close_dialog,
        ).pack(side="right")

        self._render_entries()
        self._finalize_modal()

    def _render_entries(self) -> None:
        for child in self._scroll.winfo_children():
            child.destroy()

        if not self._entries:
            self._clear_btn.configure(state="disabled")
            ctk.CTkLabel(
                self._scroll,
                text=t("recent_empty"),
                font=ctk.CTkFont(size=13),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=0, pady=60)
            return

        self._clear_btn.configure(state="normal")
        title_font = ctk.CTkFont(size=13, weight="bold")
        sub_font = ctk.CTkFont(size=11)

        for idx, item in enumerate(self._entries):
            url = str(item.get("url") or "")
            title = str(item.get("title") or url)
            count = int(item.get("track_count") or 0)
            subtitle = (
                f"{count} tracks  •  {truncate_middle(url, 46)}"
                if count > 0
                else truncate_middle(url, 56)
            )

            card = ctk.CTkFrame(
                self._scroll,
                fg_color=ROW_ALT_BG if idx % 2 == 1 else ROW_BG,
                border_width=1,
                border_color=CARD_BORDER,
                corner_radius=10,
            )
            card.grid(row=idx, column=0, sticky="ew", padx=4, pady=4)

            info = ctk.CTkFrame(card, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=12, pady=8)

            lbl_title = ctk.CTkLabel(
                info,
                text=title,
                font=title_font,
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            lbl_title.pack(anchor="w")

            lbl_sub = ctk.CTkLabel(
                info,
                text=subtitle,
                font=sub_font,
                text_color=TEXT_SECONDARY,
                anchor="w",
            )
            lbl_sub.pack(anchor="w")

            ctk.CTkButton(
                card,
                text=t("playlist_load_btn"),
                width=76,
                height=28,
                fg_color=SPOTIFY_GREEN,
                hover_color=SPOTIFY_GREEN_HOVER,
                text_color="#ffffff",
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda target_url=url: self._pick(target_url),
            ).pack(side="right", padx=10, pady=8)

            for widget in (card, info, lbl_title, lbl_sub):
                widget.bind("<Button-1>", lambda _e, target_url=url: self._pick(target_url))

    def _pick(self, url: str) -> None:
        self._close_dialog()
        self._on_select(url)

    def _handle_clear(self) -> None:
        self._entries = []
        self._on_clear()
        self._render_entries()


# ══════════════════════════════════════════════════════════════════
# Settings Dialog (Modern 4-Tab Layout)
# ══════════════════════════════════════════════════════════════════


class SettingsDialog(BaseModalDialog):
    """Modal 4-tab dialog for audio/files, lyrics/tags, YouTube auth, and Spotify/theme."""

    def __init__(
        self,
        parent: SpodoApp,
        config: dict[str, Any],
        on_save: Callable[[dict[str, Any]], None],
        on_close: Callable[[], None] | None = None,
        initial_tab: str | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("settings_title"),
            width=640,
            height=600,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )

        self._on_save = on_save
        self._sync_gen = 0
        self._test_gen = 0
        self._secret_visible = False

        # Tabview container
        self._tabview = ctk.CTkTabview(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
            segmented_button_fg_color=PILL_BG,
            segmented_button_selected_color=SPOTIFY_GREEN,
            segmented_button_selected_hover_color=SPOTIFY_GREEN_HOVER,
            segmented_button_unselected_color=PILL_BG,
            segmented_button_unselected_hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self._tabview.pack(fill="both", expand=True, padx=16, pady=(12, 6))

        tab_audio = self._tabview.add(t("tab_audio_files"))
        tab_lyrics = self._tabview.add(t("tab_lyrics_tags"))
        tab_youtube = self._tabview.add(t("tab_youtube_auth"))
        tab_spotify = self._tabview.add(t("tab_spotify_theme"))

        self._build_audio_tab(tab_audio, config)
        self._build_lyrics_tab(tab_lyrics, config)
        self._build_youtube_tab(tab_youtube, config)
        self._build_spotify_tab(tab_spotify, config)

        if initial_tab and initial_tab in (
            t("tab_audio_files"),
            t("tab_lyrics_tags"),
            t("tab_youtube_auth"),
            t("tab_spotify_theme"),
        ):
            self._tabview.set(initial_tab)

        # Footer outside Tabview: inline error banner + Cancel / Save
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(4, 14))

        self._error_label = ctk.CTkLabel(
            footer,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_ERROR,
            justify="left",
            anchor="w",
            wraplength=590,
        )

        btn_row = ctk.CTkFrame(footer, fg_color="transparent")
        btn_row.pack(fill="x", pady=(4, 0))

        ctk.CTkButton(
            btn_row,
            text=t("save_settings"),
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            command=self._save,
            width=172,
            height=38,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="right")

        ctk.CTkButton(
            btn_row,
            text=t("cancel_btn"),
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=self._close_dialog,
            width=102,
            height=38,
            font=ctk.CTkFont(size=13),
        ).pack(side="right", padx=(0, 10))

        self._finalize_modal()

    def select_tab(self, tab_name: str) -> None:
        """Programmatically focus a specific settings tab if valid."""
        try:
            self._tabview.set(tab_name)
        except Exception:
            pass

    # --- Tab 1: Audio & Files ---

    def _build_audio_tab(self, parent: ctk.CTkFrame, config: dict[str, Any]) -> None:
        body = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=4, pady=4)

        ctk.CTkLabel(
            body,
            text=t("sec_audio"),
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=8, pady=(4, 8))

        row_fmt = ctk.CTkFrame(body, fg_color="transparent")
        row_fmt.pack(fill="x", padx=8, pady=(2, 2))

        ctk.CTkLabel(row_fmt, text=t("format_label"), text_color=TEXT_PRIMARY).pack(side="left")
        init_fmt = str(config.get("output_format") or "mp3").lower()
        if init_fmt not in SUPPORTED_FORMATS:
            init_fmt = "mp3"
        self._format_var = ctk.StringVar(master=self, value=init_fmt)
        self._format_menu = ctk.CTkOptionMenu(
            row_fmt,
            variable=self._format_var,
            values=list(SUPPORTED_FORMATS),
            command=self._on_format_change,
            width=115,
            fg_color=PILL_BG,
            button_color=PILL_HOVER,
            button_hover_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
        )
        self._format_menu.pack(side="left", padx=(8, 24))

        ctk.CTkLabel(row_fmt, text=t("bitrate_label"), text_color=TEXT_PRIMARY).pack(side="left")
        init_bitrate = str(config.get("bitrate") or "320k").lower()
        if init_bitrate not in SUPPORTED_BITRATES:
            init_bitrate = "320k"
        self._bitrate_var = ctk.StringVar(master=self, value=init_bitrate)
        self._bitrate_menu = ctk.CTkOptionMenu(
            row_fmt,
            variable=self._bitrate_var,
            values=list(SUPPORTED_BITRATES),
            width=115,
            fg_color=PILL_BG,
            button_color=PILL_HOVER,
            button_hover_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
        )
        self._bitrate_menu.pack(side="left", padx=8)

        self._lossless_note = ctk.CTkLabel(
            body,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        )
        self._lossless_note.pack(anchor="w", padx=8, pady=(2, 6))

        # Concurrent downloads segmented control
        row_workers = ctk.CTkFrame(body, fg_color="transparent")
        row_workers.pack(fill="x", padx=8, pady=(4, 2))

        ctk.CTkLabel(row_workers, text=t("concurrent_label"), text_color=TEXT_PRIMARY).pack(
            side="left"
        )
        cur_concurrent = str(config.get("concurrent_downloads", 2))
        if cur_concurrent not in ("1", "2", "3", "4"):
            cur_concurrent = "2"
        self._concurrent_var = ctk.StringVar(master=self, value=cur_concurrent)
        self._concurrent_seg = ctk.CTkSegmentedButton(
            row_workers,
            values=["1", "2", "3", "4"],
            variable=self._concurrent_var,
            selected_color=SPOTIFY_GREEN,
            selected_hover_color=SPOTIFY_GREEN_HOVER,
            unselected_color=PILL_BG,
            unselected_hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            width=160,
        )
        self._concurrent_seg.pack(side="left", padx=(12, 0))

        ctk.CTkLabel(
            body,
            text=t("concurrent_sub"),
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).pack(anchor="w", padx=8, pady=(2, 8))

        # Download speed limit selector
        row_speed = ctk.CTkFrame(body, fg_color="transparent")
        row_speed.pack(fill="x", padx=8, pady=(2, 8))

        ctk.CTkLabel(row_speed, text=t("speed_limit_label"), text_color=TEXT_PRIMARY).pack(
            side="left"
        )
        raw_speed = str(config.get("speed_limit") or "unlimited").strip()
        init_speed = (
            t("speed_unlimited")
            if raw_speed.lower() == "unlimited" or raw_speed not in SPEED_LIMIT_OPTIONS
            else raw_speed
        )
        speed_display_values = [
            t("speed_unlimited") if opt == "unlimited" else opt
            for opt in SPEED_LIMIT_OPTIONS
        ]
        self._speed_limit_var = ctk.StringVar(master=self, value=init_speed)
        self._speed_limit_menu = ctk.CTkOptionMenu(
            row_speed,
            variable=self._speed_limit_var,
            values=speed_display_values,
            width=125,
            fg_color=PILL_BG,
            button_color=PILL_HOVER,
            button_hover_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
        )
        self._speed_limit_menu.pack(side="left", padx=(10, 0))

        # Filename template selector + live preview
        ctk.CTkLabel(
            body,
            text=t("filename_template_label"),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=8, pady=(4, 4))

        init_template = str(config.get("filename_template") or DEFAULT_FILENAME_TEMPLATE).strip()
        if not init_template:
            init_template = DEFAULT_FILENAME_TEMPLATE
        self._template_var = ctk.StringVar(master=self, value=init_template)
        self._template_combo = ctk.CTkComboBox(
            body,
            values=list(FILENAME_TEMPLATES),
            variable=self._template_var,
            command=self._on_template_change,
            height=34,
            font=ctk.CTkFont(size=12),
            fg_color=ROW_ALT_BG,
            border_color=CARD_BORDER,
            button_color=PILL_HOVER,
            button_hover_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
        )
        self._template_combo.pack(fill="x", padx=8)
        self._template_var.trace_add("write", lambda *_args: self._refresh_template_preview())

        preview_card = ctk.CTkFrame(
            body,
            fg_color=ROW_ALT_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=8,
        )
        preview_card.pack(fill="x", padx=8, pady=(6, 12))

        self._template_preview_label = ctk.CTkLabel(
            preview_card,
            text="",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=TEXT_SUCCESS,
            anchor="w",
        )
        self._template_preview_label.pack(fill="x", padx=10, pady=6)

        # File organization switches
        self._create_subfolder_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("create_subfolder", True)),
        )
        ctk.CTkSwitch(
            body,
            text=t("create_subfolder_label"),
            variable=self._create_subfolder_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=8, pady=(4, 6))

        self._export_m3u8_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("export_m3u8", True)),
        )
        ctk.CTkSwitch(
            body,
            text=t("export_m3u8_label"),
            variable=self._export_m3u8_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=8, pady=(4, 2))
        ctk.CTkLabel(
            body,
            text=t("export_m3u8_sub"),
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).pack(anchor="w", padx=8, pady=(0, 6))

        self._skip_existing_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("skip_existing", True)),
        )
        ctk.CTkSwitch(
            body,
            text=t("skip_existing_label"),
            variable=self._skip_existing_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=8, pady=(4, 6))

        self._upgrade_existing_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("upgrade_existing", False)),
        )
        self._upgrade_existing_switch = ctk.CTkSwitch(
            body,
            text=t("upgrade_existing_label"),
            variable=self._upgrade_existing_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        )
        self._upgrade_existing_switch.pack(anchor="w", padx=8, pady=(4, 6))

        self._replace_old_format_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("replace_old_format", True)),
        )
        self._replace_old_format_switch = ctk.CTkSwitch(
            body,
            text=t("replace_old_format_label"),
            variable=self._replace_old_format_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        )
        self._replace_old_format_switch.pack(anchor="w", padx=8, pady=(4, 6))

        self._normalize_audio_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("normalize_audio", False)),
        )
        self._normalize_audio_switch = ctk.CTkSwitch(
            body,
            text=t("normalize_audio_label"),
            variable=self._normalize_audio_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        )
        self._normalize_audio_switch.pack(anchor="w", padx=8, pady=(4, 6))

        self._notify_complete_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("notify_on_complete", True)),
        )
        self._notify_complete_switch = ctk.CTkSwitch(
            body,
            text=t("notify_complete_label"),
            variable=self._notify_complete_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
        )
        self._notify_complete_switch.pack(anchor="w", padx=8, pady=(4, 8))

        self._sync_bitrate_state()
        self._refresh_template_preview()

    # --- Tab 2: Lyrics & Tags ---

    def _build_lyrics_tab(self, parent: ctk.CTkFrame, config: dict[str, Any]) -> None:
        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=10)

        ctk.CTkLabel(
            body,
            text=t("lyrics_section"),
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w", pady=(2, 10))

        self._embed_lyrics_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("embed_lyrics", True)),
        )
        ctk.CTkSwitch(
            body,
            text=t("embed_lyrics_label"),
            variable=self._embed_lyrics_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=13),
        ).pack(anchor="w", pady=(2, 10))

        self._save_lrc_var = ctk.BooleanVar(
            master=self,
            value=bool(config.get("save_lrc", False)),
        )
        ctk.CTkSwitch(
            body,
            text=t("save_lrc_label"),
            variable=self._save_lrc_var,
            progress_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=13),
        ).pack(anchor="w", pady=(2, 10))

        ctk.CTkLabel(
            body,
            text=t("lyrics_hint"),
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            wraplength=540,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(2, 18))

        # Sleek metadata tags summary card
        summary_card = ctk.CTkFrame(
            body,
            fg_color=ROW_ALT_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        summary_card.pack(fill="x", pady=(4, 8))

        ctk.CTkLabel(
            summary_card,
            text=f"🏷️  {t('tags_summary_title')}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_SUCCESS,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            summary_card,
            text=t("tags_summary_body"),
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            wraplength=520,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 14))

    # --- Tab 3: YouTube Auth ---

    def _build_youtube_tab(self, parent: ctk.CTkFrame, config: dict[str, Any]) -> None:
        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=10)

        ctk.CTkLabel(
            body,
            text=t("sec_cookies"),
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w", pady=(2, 2))
        ctk.CTkLabel(
            body,
            text=t("sec_cookies_sub"),
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).pack(anchor="w", pady=(0, 12))

        row_cookie = ctk.CTkFrame(body, fg_color="transparent")
        row_cookie.pack(fill="x", pady=2)

        ctk.CTkLabel(row_cookie, text=t("cookie_source"), text_color=TEXT_PRIMARY).pack(side="left")
        browser_choices = ["none", *SUPPORTED_BROWSERS, "file"]
        cur_cookie_src = str(config.get("cookie_source") or "none").lower()
        if cur_cookie_src not in browser_choices:
            cur_cookie_src = "none"
        self._cookie_var = ctk.StringVar(master=self, value=cur_cookie_src)
        self._cookie_menu = ctk.CTkOptionMenu(
            row_cookie,
            variable=self._cookie_var,
            values=browser_choices,
            command=self._on_cookie_source_change,
            width=135,
            fg_color=PILL_BG,
            button_color=PILL_HOVER,
            button_hover_color=SPOTIFY_GREEN,
            text_color=TEXT_PRIMARY,
        )
        self._cookie_menu.pack(side="left", padx=(8, 12))

        ctk.CTkButton(
            row_cookie,
            text=t("cookie_help"),
            width=124,
            height=28,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
            command=self._open_cookie_help,
        ).pack(side="left")

        # Dedicated placeholder container directly beneath the dropdown
        self._cookie_subpanel = ctk.CTkFrame(body, fg_color="transparent")
        self._cookie_subpanel.pack(fill="x", pady=(10, 4))

        # Browser sync sub-panel
        self._browser_frame = ctk.CTkFrame(self._cookie_subpanel, fg_color="transparent")
        browser_btn_row = ctk.CTkFrame(self._browser_frame, fg_color="transparent")
        browser_btn_row.pack(fill="x")

        self._sync_btn = ctk.CTkButton(
            browser_btn_row,
            text=t("sync_browser", browser=self._cookie_var.get().capitalize()),
            width=190,
            height=30,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=self._sync_cookies,
        )
        self._sync_btn.pack(side="left", padx=(0, 8))

        self._clear_cookies_btn = ctk.CTkButton(
            browser_btn_row,
            text=t("clear_cookies_btn"),
            width=82,
            height=30,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11),
            command=self._clear_cookie_cache,
        )
        self._clear_cookies_btn.pack(side="left")

        self._sync_status = ctk.CTkLabel(
            self._browser_frame,
            text="",
            font=ctk.CTkFont(size=11),
            anchor="w",
            wraplength=540,
            justify="left",
        )
        self._sync_status.pack(fill="x", pady=(6, 0))

        # File picker sub-panel
        self._file_frame = ctk.CTkFrame(self._cookie_subpanel, fg_color="transparent")
        self._file_frame.grid_columnconfigure(0, weight=1)
        self._cookie_file_entry = ctk.CTkEntry(
            self._file_frame,
            placeholder_text=t("cookie_path_placeholder"),
            height=32,
        )
        self._cookie_file_entry.insert(0, str(config.get("cookie_file") or ""))
        self._cookie_file_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            self._file_frame,
            text=t("browse"),
            width=105,
            height=32,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=self._browse_cookie_file,
        ).grid(row=0, column=1)

        # Connection test row
        row_test = ctk.CTkFrame(body, fg_color="transparent")
        row_test.pack(fill="x", pady=(14, 4))

        self._test_btn = ctk.CTkButton(
            row_test,
            text=t("test_connection"),
            width=152,
            height=32,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._test_cookies,
        )
        self._test_btn.pack(side="left")

        self._test_result_label = ctk.CTkLabel(
            row_test,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            wraplength=390,
            justify="left",
        )
        self._test_result_label.pack(side="left", padx=12, fill="x", expand=True)

        self._update_cookie_view()

    # --- Tab 4: Spotify & Theme ---

    def _build_spotify_tab(self, parent: ctk.CTkFrame, config: dict[str, Any]) -> None:
        body = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=4, pady=4)

        row_sp_head = ctk.CTkFrame(body, fg_color="transparent")
        row_sp_head.pack(fill="x", padx=8, pady=(4, 2))

        ctk.CTkLabel(
            row_sp_head,
            text=t("sec_spotify"),
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        ctk.CTkButton(
            row_sp_head,
            text="🌐 Dashboard",
            width=108,
            height=26,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=lambda: webbrowser.open("https://developer.spotify.com/dashboard"),
        ).pack(side="right")

        ctk.CTkLabel(
            body,
            text=t("sec_spotify_sub"),
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).pack(anchor="w", padx=8, pady=(0, 8))

        ctk.CTkLabel(body, text=t("client_id"), text_color=TEXT_PRIMARY).pack(
            anchor="w", padx=8, pady=(4, 2)
        )
        self._id_entry = ctk.CTkEntry(
            body,
            height=34,
            placeholder_text="Paste your Client ID (e.g. 4a8b7c9e0123456789abcdef01234567)",
        )
        cur_id = str(config.get("client_id") or "").strip()
        if cur_id and not is_placeholder_credential(cur_id):
            self._id_entry.insert(0, cur_id)
        self._id_entry.pack(fill="x", padx=8)

        ctk.CTkLabel(body, text=t("client_secret"), text_color=TEXT_PRIMARY).pack(
            anchor="w", padx=8, pady=(10, 2)
        )
        secret_row = ctk.CTkFrame(body, fg_color="transparent")
        secret_row.pack(fill="x", padx=8)
        secret_row.grid_columnconfigure(0, weight=1)

        self._secret_entry = ctk.CTkEntry(
            secret_row,
            height=34,
            show="•",
            placeholder_text="Paste your Client Secret",
        )
        cur_secret = str(config.get("client_secret") or "").strip()
        if cur_secret and not is_placeholder_credential(cur_secret):
            self._secret_entry.insert(0, cur_secret)
        self._secret_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self._secret_toggle_btn = ctk.CTkButton(
            secret_row,
            text=t("show_secret"),
            width=68,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._toggle_secret_visibility,
        )
        self._secret_toggle_btn.grid(row=0, column=1)

        ctk.CTkLabel(body, text=t("redirect_uri"), text_color=TEXT_PRIMARY).pack(
            anchor="w", padx=8, pady=(10, 2)
        )
        self._uri_entry = ctk.CTkEntry(body, height=34)
        self._uri_entry.insert(0, str(config.get("redirect_uri") or DEFAULT_REDIRECT_URI))
        self._uri_entry.pack(fill="x", padx=8)

        # Appearance mode
        ctk.CTkLabel(
            body,
            text=t("sec_ui"),
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=8, pady=(18, 6))

        row_theme = ctk.CTkFrame(body, fg_color="transparent")
        row_theme.pack(fill="x", padx=8, pady=(2, 8))

        ctk.CTkLabel(row_theme, text=t("theme_label"), text_color=TEXT_PRIMARY).pack(side="left")
        current_mode = str(config.get("appearance_mode") or "dark").lower()
        mode_map = {
            "dark": t("theme_dark"),
            "light": t("theme_light"),
            "system": t("theme_system"),
        }
        self._theme_var = ctk.StringVar(
            master=self,
            value=mode_map.get(current_mode, t("theme_dark")),
        )
        self._theme_seg = ctk.CTkSegmentedButton(
            row_theme,
            values=[t("theme_dark"), t("theme_light"), t("theme_system")],
            variable=self._theme_var,
            selected_color=SPOTIFY_GREEN,
            selected_hover_color=SPOTIFY_GREEN_HOVER,
            unselected_color=PILL_BG,
            unselected_hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            width=240,
        )
        self._theme_seg.pack(side="left", padx=(12, 0))

    # --- Settings Dialog Handlers ---

    def _toggle_secret_visibility(self) -> None:
        self._secret_visible = not self._secret_visible
        self._secret_entry.configure(show="" if self._secret_visible else "•")
        self._secret_toggle_btn.configure(
            text=t("hide_secret") if self._secret_visible else t("show_secret")
        )

    def _on_format_change(self, _val: str) -> None:
        self._sync_bitrate_state()
        self._refresh_template_preview()

    def _on_template_change(self, _val: str) -> None:
        self._refresh_template_preview()

    def _refresh_template_preview(self) -> None:
        if self._closed:
            return
        tmpl = self._template_var.get()
        fmt = self._format_var.get().lower()
        preview = format_filename_preview(tmpl, fmt)
        self._template_preview_label.configure(
            text=f"{t('filename_preview_label')} {preview}"
        )

    def _sync_bitrate_state(self) -> None:
        fmt = self._format_var.get().lower()
        if fmt in LOSSLESS_FORMATS:
            self._bitrate_menu.configure(state="disabled")
            self._lossless_note.configure(text=t("bitrate_lossless_note"))
        else:
            self._bitrate_menu.configure(state="normal")
            self._lossless_note.configure(text="")

    def _update_cookie_view(self) -> None:
        val = self._cookie_var.get().lower()
        self._browser_frame.pack_forget()
        self._file_frame.pack_forget()
        self._test_result_label.configure(text="", text_color=TEXT_SECONDARY)

        if val == "file":
            self._file_frame.pack(fill="x")
        elif val in SUPPORTED_BROWSERS:
            self._sync_btn.configure(
                state="normal",
                text=t("sync_browser", browser=val.capitalize()),
            )
            count = get_saved_cookie_count()
            if count > 0:
                self._sync_status.configure(
                    text=t("sync_saved", count=count),
                    text_color=TEXT_SUCCESS,
                )
            else:
                self._sync_status.configure(
                    text=t("sync_empty"),
                    text_color=TEXT_SECONDARY,
                )
            self._browser_frame.pack(fill="x")

    def _on_cookie_source_change(self, _val: str) -> None:
        self._sync_gen += 1
        self._test_gen += 1
        self._test_btn.configure(state="normal", text=t("test_connection"))
        self._update_cookie_view()

    def _clear_cookie_cache(self) -> None:
        try:
            clear_saved_cookies()
        except Exception:
            logger.exception("Failed to clear saved cookies")
        self._sync_status.configure(text=t("cookies_cleared"), text_color=TEXT_SECONDARY)

    def _sync_cookies(self) -> None:
        src = self._cookie_var.get().lower()
        self._sync_gen += 1
        gen = self._sync_gen
        self._sync_btn.configure(state="disabled", text=t("syncing"))
        self._sync_status.configure(text=t("sync_fetching"), text_color=TEXT_SECONDARY)

        def worker() -> None:
            try:
                ok, msg, count = sync_browser_cookies(src)
            except Exception as exc:
                ok, msg, count = False, str(exc), 0
            self.ui_call(self._on_sync_done, gen, src, ok, msg, count)

        threading.Thread(target=worker, daemon=True).start()

    def _on_sync_done(self, gen: int, src: str, ok: bool, msg: str, _count: int) -> None:
        if gen != self._sync_gen or self._cookie_var.get().lower() != src:
            return
        self._sync_btn.configure(
            state="normal",
            text=t("sync_browser", browser=src.capitalize()),
        )
        color = TEXT_SUCCESS if ok else TEXT_WARNING
        self._sync_status.configure(text=strip_ansi(msg), text_color=color)

    def _browse_cookie_file(self) -> None:
        filename = filedialog.askopenfilename(
            parent=self,
            title=t("select_cookies_file"),
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if filename:
            self._cookie_file_entry.delete(0, "end")
            self._cookie_file_entry.insert(0, filename)

    def _open_cookie_help(self) -> None:
        CookieHelpDialog(self)

    def _test_cookies(self) -> None:
        src = self._cookie_var.get().lower()
        cf = self._cookie_file_entry.get().strip()
        self._test_gen += 1
        gen = self._test_gen
        self._test_btn.configure(state="disabled", text=t("testing_connection"))
        self._test_result_label.configure(
            text=t("checking_connection"),
            text_color=TEXT_SECONDARY,
        )

        def worker() -> None:
            try:
                ok, msg = test_youtube_auth(src, cf)
            except Exception as exc:
                ok, msg = False, str(exc)
            self.ui_call(self._on_test_done, gen, src, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, gen: int, src: str, ok: bool, msg: str) -> None:
        if gen != self._test_gen or self._cookie_var.get().lower() != src:
            return
        color = TEXT_SUCCESS if ok else TEXT_ERROR
        self._test_result_label.configure(text=strip_ansi(msg), text_color=color)
        self._test_btn.configure(state="normal", text=t("test_connection"))

    def _save(self) -> None:
        chosen_theme_str = self._theme_var.get()
        if chosen_theme_str == t("theme_light"):
            new_mode = "light"
        elif chosen_theme_str == t("theme_system"):
            new_mode = "system"
        else:
            new_mode = "dark"

        try:
            concurrent = int(self._concurrent_var.get())
        except (ValueError, TypeError):
            concurrent = -1

        template_val = self._template_var.get().strip() or DEFAULT_FILENAME_TEMPLATE
        chosen_speed = self._speed_limit_var.get().strip()
        speed_limit_val = (
            "unlimited" if chosen_speed == t("speed_unlimited") or not chosen_speed else chosen_speed
        )

        edited: dict[str, Any] = {
            "client_id": self._id_entry.get().strip(),
            "client_secret": self._secret_entry.get().strip(),
            "redirect_uri": self._uri_entry.get().strip() or DEFAULT_REDIRECT_URI,
            "output_format": self._format_var.get().lower(),
            "bitrate": self._bitrate_var.get().lower(),
            "concurrent_downloads": concurrent,
            "speed_limit": speed_limit_val,
            "filename_template": template_val,
            "create_subfolder": bool(self._create_subfolder_var.get()),
            "export_m3u8": bool(self._export_m3u8_var.get()),
            "skip_existing": bool(self._skip_existing_var.get()),
            "upgrade_existing": bool(self._upgrade_existing_var.get()),
            "replace_old_format": bool(self._replace_old_format_var.get()),
            "normalize_audio": bool(self._normalize_audio_var.get()),
            "notify_on_complete": bool(self._notify_complete_var.get()),
            "embed_lyrics": bool(self._embed_lyrics_var.get()),
            "save_lrc": bool(self._save_lrc_var.get()),
            "cookie_source": self._cookie_var.get().lower(),
            "cookie_file": self._cookie_file_entry.get().strip(),
            "appearance_mode": new_mode,
        }

        errors = validate_settings(edited)
        if errors:
            self._error_label.configure(
                text=f"{t('settings_invalid_title')}:\n• " + "\n• ".join(errors)
            )
            self._error_label.pack(fill="x", pady=(0, 6))
            return

        self._error_label.pack_forget()
        self._on_save(edited)
        self._close_dialog()


# ══════════════════════════════════════════════════════════════════
# About Dialog
# ══════════════════════════════════════════════════════════════════


class AboutDialog(BaseModalDialog):
    """Information dialog about Spodo."""

    def __init__(
        self,
        parent: SpodoApp,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, t("about_title"), width=490, height=390, on_close=on_close)

        ctk.CTkLabel(
            self,
            text="🎵 Spodo",
            font=ctk.CTkFont(size=24, weight="bold"),
            text_color=TEXT_SUCCESS,
        ).pack(pady=(22, 2))

        ctk.CTkLabel(
            self,
            text=f"Spotify Playlist & Track Downloader  •  v{APP_VERSION}",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
        ).pack(pady=(0, 14))

        card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        card.pack(fill="both", expand=True, padx=22, pady=(0, 16))

        info_msg = (
            "Spodo is an open-source Spotify downloader, built by Jente\n"
            "in collaboration with Google Gemini.\n\n"
            "🧑‍💻 Jente (@jente509) — Project Creator (IT Student)\n"
            "🤖 Google Gemini — Code Architecture & Development\n\n"
            "Features smart YouTube matching, 6 audio formats, cover art,\n"
            "synced LRCLIB lyrics, custom filename templates & CSV export.\n"
            "Enjoy your music! 🎧"
        )

        ctk.CTkLabel(
            card,
            text=info_msg,
            font=ctk.CTkFont(size=12),
            justify="center",
            text_color=TEXT_PRIMARY,
        ).pack(padx=16, pady=22)

        ctk.CTkButton(
            self,
            text=t("close"),
            width=120,
            height=34,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._close_dialog,
        ).pack(pady=(0, 18))

        self._finalize_modal()


# ══════════════════════════════════════════════════════════════════
# Spotify Login Help Dialog
# ══════════════════════════════════════════════════════════════════


class SpotifyLoginHelpDialog(BaseModalDialog):
    """Shown when the user tries to log in without Spotify API credentials configured."""

    def __init__(
        self,
        parent: SpodoApp,
        redirect_uri: str,
        on_open_settings: Callable[[], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("login_help_title"),
            width=540,
            height=490,
            on_close=on_close,
        )

        ctk.CTkLabel(
            self,
            text="🔑 Spotify Login",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=TEXT_SUCCESS,
        ).pack(pady=(18, 4))

        card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        card.pack(fill="both", expand=True, padx=20, pady=(6, 16))

        tip_header = "💡 Tip: Login is usually NOT required!"
        tip_body = (
            "For public playlists, albums, and tracks, no login is needed.\n"
            "Simply paste any Spotify URL directly into the search bar!\n"
        )
        req_header = "When do you need to log in?"
        req_body = (
            "Only to access your personal private playlists or 'Liked Songs'.\n\n"
            "Steps to log in:\n"
            "1. Visit developer.spotify.com/dashboard and log in.\n"
            "2. Create a free app and add this Redirect URI:\n"
            f"   {redirect_uri or DEFAULT_REDIRECT_URI}\n"
            "3. Copy your Client ID & Client Secret into Spodo Settings (⚙)."
        )

        ctk.CTkLabel(
            card,
            text=tip_header,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_SUCCESS,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(14, 2))

        ctk.CTkLabel(
            card,
            text=tip_body,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 10))

        ctk.CTkLabel(
            card,
            text=req_header,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(4, 2))

        ctk.CTkLabel(
            card,
            text=req_body,
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(0, 16))

        ctk.CTkButton(
            btn_row,
            text="🌐 Dashboard",
            width=130,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=lambda: webbrowser.open("https://developer.spotify.com/dashboard"),
        ).pack(side="left", padx=(0, 8))

        def open_settings_and_close() -> None:
            self._close_dialog()
            on_open_settings()

        ctk.CTkButton(
            btn_row,
            text=t("open_settings_btn"),
            width=160,
            height=34,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=open_settings_and_close,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text=t("close"),
            width=90,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            command=self._close_dialog,
        ).pack(side="right")

        self._finalize_modal()


# ══════════════════════════════════════════════════════════════════
# Playlist Picker Dialog (with live search filter)
# ══════════════════════════════════════════════════════════════════


class PlaylistPickerDialog(BaseModalDialog):
    """Modal dialog displaying the logged-in user's Spotify playlists with search filtering."""

    def __init__(
        self,
        parent: SpodoApp,
        playlists: list[dict[str, Any]],
        on_select: Callable[[dict[str, Any]], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("choose_playlist_title"),
            width=620,
            height=540,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )

        self._on_select = on_select
        self._items: list[tuple[ctk.CTkFrame, str]] = []

        ctk.CTkLabel(
            self,
            text=t("choose_playlist_heading"),
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(pady=(14, 6))

        search_row = ctk.CTkFrame(self, fg_color="transparent")
        search_row.pack(fill="x", padx=14, pady=(0, 8))
        search_row.grid_columnconfigure(0, weight=1)

        self._search_entry = ctk.CTkEntry(
            search_row,
            placeholder_text=t("playlist_search_placeholder"),
            height=34,
            font=ctk.CTkFont(size=12),
        )
        self._search_entry.grid(row=0, column=0, sticky="ew")
        self._search_entry.bind("<KeyRelease>", lambda _e: self._apply_filter())

        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        self._scroll.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self._scroll.grid_columnconfigure(0, weight=1)

        title_font = ctk.CTkFont(size=13, weight="bold")
        sub_font = ctk.CTkFont(size=11)

        for idx, pl in enumerate(playlists):
            if not isinstance(pl, dict):
                continue
            name = str(pl.get("name") or "Untitled Playlist")
            owner = str(pl.get("owner") or "Unknown")
            tracks_total = pl.get("tracks_total") or 0

            frame = ctk.CTkFrame(
                self._scroll,
                fg_color=ROW_ALT_BG if idx % 2 == 1 else ROW_BG,
                border_width=1,
                border_color=CARD_BORDER,
                corner_radius=10,
            )
            frame.grid(row=idx, column=0, sticky="ew", pady=3, padx=4)

            info_frame = ctk.CTkFrame(frame, fg_color="transparent")
            info_frame.pack(side="left", fill="x", expand=True, padx=12, pady=6)

            ctk.CTkLabel(
                info_frame,
                text=name,
                font=title_font,
                anchor="w",
                text_color=TEXT_PRIMARY,
            ).pack(anchor="w")
            ctk.CTkLabel(
                info_frame,
                text=f"{owner}  •  {tracks_total} tracks",
                font=sub_font,
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).pack(anchor="w")

            ctk.CTkButton(
                frame,
                text=t("playlist_load_btn"),
                width=74,
                height=28,
                fg_color=SPOTIFY_GREEN,
                hover_color=SPOTIFY_GREEN_HOVER,
                text_color="#ffffff",
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda p=pl: self._pick(p),
            ).pack(side="right", padx=10, pady=6)

            self._items.append((frame, f"{name} {owner}".lower()))

        self._no_match_label = ctk.CTkLabel(
            self._scroll,
            text=t("playlist_no_matches"),
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
        )

        self._finalize_modal()
        self._search_entry.focus_set()

    def _apply_filter(self) -> None:
        query = self._search_entry.get().strip().lower()
        visible_count = 0
        for frame, haystack in self._items:
            if not query or query in haystack:
                frame.grid()
                visible_count += 1
            else:
                frame.grid_remove()

        if visible_count == 0 and self._items:
            self._no_match_label.grid(row=len(self._items) + 1, column=0, pady=30)
        else:
            self._no_match_label.grid_remove()

    def _pick(self, playlist: dict[str, Any]) -> None:
        self._close_dialog()
        self._on_select(playlist)


# ══════════════════════════════════════════════════════════════════
# Batch Multi-URL Import Dialog (v2.1)
# ══════════════════════════════════════════════════════════════════


class BatchUrlDialog(BaseModalDialog):
    """Modal dialog for pasting or loading multiple Spotify URLs to merge & fetch."""

    def __init__(
        self,
        parent: SpodoApp,
        on_submit: Callable[[list[str]], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("batch_title"),
            width=580,
            height=450,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )
        self._on_submit = on_submit

        ctk.CTkLabel(
            self,
            text=f"📥  {t('batch_title')}",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 2))

        ctk.CTkLabel(
            self,
            text=t("batch_subtitle"),
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            wraplength=540,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=18, pady=(0, 10))

        self._textbox = ctk.CTkTextbox(
            self,
            height=210,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color=ROW_ALT_BG,
            text_color=TEXT_PRIMARY,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=10,
            wrap="none",
        )
        self._textbox.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        self._textbox.bind("<KeyRelease>", lambda _e: self._update_detected_count())
        self._textbox.bind("<<Paste>>", lambda _e: self.after_idle(self._update_detected_count))

        status_row = ctk.CTkFrame(self, fg_color="transparent")
        status_row.pack(fill="x", padx=18, pady=(0, 6))

        self._count_label = ctk.CTkLabel(
            status_row,
            text="0 Spotify links detected",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self._count_label.pack(side="left")

        self._warn_label = ctk.CTkLabel(
            status_row,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_WARNING,
            anchor="e",
        )
        self._warn_label.pack(side="right")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=18, pady=(4, 14))

        ctk.CTkButton(
            footer,
            text=t("batch_paste_btn"),
            width=136,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._paste_clipboard,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            footer,
            text=t("batch_load_file_btn"),
            width=102,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._load_txt_file,
        ).pack(side="left")

        ctk.CTkButton(
            footer,
            text=t("batch_fetch_btn"),
            width=120,
            height=34,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._submit,
        ).pack(side="right")

        ctk.CTkButton(
            footer,
            text=t("cancel_btn"),
            width=88,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._close_dialog,
        ).pack(side="right", padx=(0, 8))

        self._finalize_modal()
        self._textbox.focus_set()

    def _get_detected_urls(self) -> list[str]:
        raw = self._textbox.get("1.0", "end")
        return extract_all_spotify_urls(raw)

    def _update_detected_count(self) -> None:
        if self._closed:
            return
        urls = self._get_detected_urls()
        count = len(urls)
        noun = "link" if count == 1 else "links"
        self._count_label.configure(
            text=f"{count} Spotify {noun} detected",
            text_color=TEXT_SUCCESS if count > 0 else TEXT_SECONDARY,
        )
        if count > 0:
            self._warn_label.configure(text="")

    def _append_text(self, chunk: str) -> None:
        cleaned = (chunk or "").strip()
        if not cleaned:
            return
        current = self._textbox.get("1.0", "end").strip()
        prefix = "\n" if current else ""
        self._textbox.insert("end", f"{prefix}{cleaned}\n")
        self._textbox.see("end")
        self._update_detected_count()

    def _paste_clipboard(self) -> None:
        try:
            clip = self.clipboard_get()
        except Exception:
            self._warn_label.configure(text=t("clipboard_empty_warn"))
            return
        if not str(clip or "").strip():
            self._warn_label.configure(text=t("clipboard_empty_warn"))
            return
        self._append_text(str(clip))

    def _load_txt_file(self) -> None:
        filename = filedialog.askopenfilename(
            parent=self,
            title=t("batch_load_file_btn"),
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not filename:
            return
        try:
            content = Path(filename).read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            self._warn_label.configure(text=str(exc))
            return
        self._append_text(content)

    def _submit(self) -> None:
        urls = self._get_detected_urls()
        if not urls:
            self._warn_label.configure(text=t("batch_no_urls"))
            return
        self._close_dialog()
        self._on_submit(urls)


# ══════════════════════════════════════════════════════════════════
# Download History & Statistics Dialog (v2.1)
# ══════════════════════════════════════════════════════════════════


class DownloadHistoryDialog(BaseModalDialog):
    """Modal dialog displaying aggregate download stats and recent session history."""

    MAX_VISIBLE_ROWS = 50

    def __init__(
        self,
        parent: SpodoApp,
        on_open_dir: Callable[[str], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("history_title"),
            width=640,
            height=540,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )
        self._on_open_dir = on_open_dir
        self._stat_value_labels: dict[str, ctk.CTkLabel] = {}

        ctk.CTkLabel(
            self,
            text=f"📊  {t('history_title')}",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        # 4 aggregate metric cards
        stats_row = ctk.CTkFrame(self, fg_color="transparent")
        stats_row.pack(fill="x", padx=18, pady=(0, 12))
        for col in range(4):
            stats_row.grid_columnconfigure(col, weight=1, uniform="stat")

        stat_specs = (
            ("sessions", t("history_stat_sessions"), TEXT_PRIMARY),
            ("downloaded", t("history_stat_downloaded"), TEXT_SUCCESS),
            ("skipped", t("history_stat_skipped"), TEXT_SECONDARY),
            ("failed", t("history_stat_failed"), TEXT_ERROR),
        )
        for col, (key, label_text, accent) in enumerate(stat_specs):
            card = ctk.CTkFrame(
                stats_row,
                fg_color=CARD_BG,
                border_width=1,
                border_color=CARD_BORDER,
                corner_radius=12,
            )
            card.grid(
                row=0,
                column=col,
                sticky="ew",
                padx=(0 if col == 0 else 4, 0 if col == 3 else 4),
            )
            val_lbl = ctk.CTkLabel(
                card,
                text="0",
                font=ctk.CTkFont(size=22, weight="bold"),
                text_color=accent,
            )
            val_lbl.pack(pady=(10, 0))
            ctk.CTkLabel(
                card,
                text=label_text,
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
            ).pack(pady=(0, 10))
            self._stat_value_labels[key] = val_lbl

        # Scrollable session list
        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        self._scroll.pack(fill="both", expand=True, padx=18, pady=(0, 12))
        self._scroll.grid_columnconfigure(0, weight=1)

        # Footer buttons
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=18, pady=(0, 14))

        self._clear_btn = ctk.CTkButton(
            footer,
            text=t("history_clear_btn"),
            width=126,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_ERROR,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._handle_clear,
        )
        self._clear_btn.pack(side="left")

        ctk.CTkButton(
            footer,
            text=t("close"),
            width=96,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._close_dialog,
        ).pack(side="right")

        self._render()
        self._finalize_modal()

    def _render(self) -> None:
        history = load_history()
        totals = summarize_history_stats(history)

        self._stat_value_labels["sessions"].configure(text=str(totals["sessions"]))
        self._stat_value_labels["downloaded"].configure(text=str(totals["downloaded"]))
        self._stat_value_labels["skipped"].configure(text=str(totals["skipped"]))
        self._stat_value_labels["failed"].configure(
            text=str(totals["failed"]),
            text_color=TEXT_ERROR if totals["failed"] > 0 else TEXT_SECONDARY,
        )

        for child in self._scroll.winfo_children():
            child.destroy()

        if not history:
            self._clear_btn.configure(state="disabled")
            ctk.CTkLabel(
                self._scroll,
                text=t("history_empty"),
                font=ctk.CTkFont(size=13),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=0, pady=70)
            return

        self._clear_btn.configure(state="normal")
        title_font = ctk.CTkFont(size=13, weight="bold")
        meta_font = ctk.CTkFont(size=11)
        badge_font = ctk.CTkFont(size=10, weight="bold")

        for idx, entry in enumerate(history[: self.MAX_VISIBLE_ROWS]):
            col_name = str(entry.get("collection_name") or "Downloads")
            ts_str = _format_history_timestamp(str(entry.get("timestamp") or ""))
            fmt = str(entry.get("output_format") or "mp3").upper()
            bitrate = str(entry.get("bitrate") or "")
            fmt_badge = fmt if fmt.lower() in LOSSLESS_FORMATS or not bitrate else f"{fmt} {bitrate}"
            dl = int(entry.get("downloaded") or 0)
            sk = int(entry.get("skipped") or 0)
            fl = int(entry.get("failed") or 0)
            cancelled = bool(entry.get("cancelled", False))
            out_dir = str(entry.get("output_dir") or "").strip()

            row_card = ctk.CTkFrame(
                self._scroll,
                fg_color=ROW_ALT_BG if idx % 2 == 1 else ROW_BG,
                border_width=1,
                border_color=CARD_BORDER,
                corner_radius=10,
            )
            row_card.grid(row=idx, column=0, sticky="ew", padx=4, pady=3)

            if out_dir and Path(out_dir).is_dir():
                ctk.CTkButton(
                    row_card,
                    text=t("details_open_folder"),
                    width=112,
                    height=28,
                    corner_radius=8,
                    fg_color=PILL_BG,
                    hover_color=PILL_HOVER,
                    text_color=TEXT_PRIMARY,
                    font=ctk.CTkFont(size=11, weight="bold"),
                    command=lambda path=out_dir: self._on_open_dir(path),
                ).pack(side="right", padx=10, pady=8)

            info = ctk.CTkFrame(row_card, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=12, pady=7)

            top_line = ctk.CTkFrame(info, fg_color="transparent")
            top_line.pack(fill="x")

            ctk.CTkLabel(
                top_line,
                text=truncate_middle(col_name, 42),
                font=title_font,
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(side="left")

            ctk.CTkLabel(
                top_line,
                text=fmt_badge,
                font=badge_font,
                text_color=TEXT_SUCCESS,
                fg_color=PILL_BG,
                corner_radius=6,
                padx=6,
                pady=1,
            ).pack(side="left", padx=(8, 0))

            stats_parts = [ts_str, f"✅ {dl}", f"⏭ {sk}", f"❌ {fl}"]
            if cancelled:
                stats_parts.append("⏹ Stopped")
            ctk.CTkLabel(
                info,
                text="  •  ".join(stats_parts),
                font=meta_font,
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).pack(anchor="w", pady=(2, 0))

    def _handle_clear(self) -> None:
        clear_download_history()
        self._render()


# ══════════════════════════════════════════════════════════════════
# Track Details Modal Dialog (v2.1)
# ══════════════════════════════════════════════════════════════════


class TrackDetailsDialog(BaseModalDialog):
    """Modal dialog showing rounded artwork, rich metadata, and local file status for one track."""

    def __init__(
        self,
        parent: SpodoApp,
        track: dict[str, Any],
        *,
        expected_path: Path | None,
        fallback_dir: str,
        is_local: bool,
        on_open_folder: Callable[[str], None],
        local_info: dict[str, Any] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            t("details_title"),
            width=580,
            height=520,
            resizable_x=False,
            resizable_y=True,
            on_close=on_close,
        )
        self._cover_image: ctk.CTkImage | None = None
        self._on_open_folder = on_open_folder

        title = str(track.get("name") or "Unknown")
        artists = str(track.get("artists") or "Unknown")
        album = str(track.get("album") or "—")
        album_artist = str(track.get("album_artist") or track.get("artists") or "—")
        release_date = str(track.get("release_date") or "—")
        duration = format_duration(track.get("duration_ms"))
        track_num = track.get("track_number")
        disc_num = track.get("disc_number")
        if track_num and disc_num:
            track_disc = f"Track {track_num}  •  Disc {disc_num}"
        elif track_num:
            track_disc = f"Track {track_num}"
        else:
            track_disc = "—"
        isrc = str(track.get("isrc") or "—")
        track_id = str(track.get("id") or "").strip()
        spotify_url = f"https://open.spotify.com/track/{track_id}" if track_id else ""

        # Header card with 88x88 cover art + title/artist + local status badge
        header_card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        header_card.pack(fill="x", padx=18, pady=(16, 10))

        art_tile = ctk.CTkFrame(
            header_card,
            width=88,
            height=88,
            fg_color=PILL_BG,
            corner_radius=12,
        )
        art_tile.pack_propagate(False)
        art_tile.pack(side="left", padx=(14, 14), pady=14)

        self._art_label = ctk.CTkLabel(
            art_tile,
            text="🎵",
            font=ctk.CTkFont(size=34),
            text_color=TEXT_SUCCESS,
        )
        self._art_label.pack(expand=True, fill="both")

        head_info = ctk.CTkFrame(header_card, fg_color="transparent")
        head_info.pack(side="left", fill="both", expand=True, padx=(0, 14), pady=14)

        ctk.CTkLabel(
            head_info,
            text=title,
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
            justify="left",
            wraplength=390,
        ).pack(anchor="w", fill="x")

        ctk.CTkLabel(
            head_info,
            text=artists,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=390,
        ).pack(anchor="w", fill="x", pady=(2, 8))

        effective_local = is_local or bool(local_info)
        badge_text = t("details_local_yes") if effective_local else t("details_local_no")
        badge_fg = BANNER_OK_BG if effective_local else PILL_BG
        badge_color = TEXT_SUCCESS if effective_local else TEXT_SECONDARY
        ctk.CTkLabel(
            head_info,
            text=badge_text,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=badge_color,
            fg_color=badge_fg,
            corner_radius=8,
            padx=10,
            pady=4,
        ).pack(anchor="w")

        if local_info and local_info.get("upgradeable"):
            upgrade_reason = str(local_info.get("reason") or "")
            ctk.CTkLabel(
                head_info,
                text=t("details_local_upgrade", reason=upgrade_reason),
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=TEXT_WARNING,
                fg_color=BANNER_WARN_BG,
                corner_radius=8,
                padx=10,
                pady=4,
            ).pack(anchor="w", pady=(5, 0))

        # Metadata table card
        meta_card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        meta_card.pack(fill="both", expand=True, padx=18, pady=(0, 12))
        meta_card.grid_columnconfigure(1, weight=1)

        expected_display = truncate_middle(str(expected_path), 58) if expected_path else "—"
        if expected_path is not None:
            try:
                if expected_path.is_file():
                    size_mb = expected_path.stat().st_size / (1024 * 1024)
                    expected_display = f"{truncate_middle(expected_path.name, 46)} ({size_mb:.1f} MB)"
            except OSError:
                pass

        rows: list[tuple[str, str]] = [
            ("Album", album),
            ("Album Artist", album_artist),
            ("Release Date", release_date),
            ("Duration", duration),
            ("Track / Disc #", track_disc),
            ("ISRC", isrc),
            ("Expected File", expected_display),
        ]
        local_path: Path | None = None
        if local_info:
            badge = format_local_audio_badge(local_info)
            raw_local_path = local_info.get("path")
            detected_name = ""
            if isinstance(raw_local_path, (str, Path)) and str(raw_local_path).strip():
                local_path = Path(raw_local_path)
                rel_folder = str(local_info.get("relative_folder") or "").strip()
                detected_name = f"{rel_folder}/{local_path.name}" if rel_folder else local_path.name
            if badge and detected_name:
                detected_display = f"{badge}  •  {truncate_middle(detected_name, 42)}"
            elif badge:
                detected_display = badge
            elif detected_name:
                detected_display = truncate_middle(detected_name, 46)
            else:
                detected_display = "—"
            rows.append((t("details_local_format"), detected_display))
        key_font = ctk.CTkFont(size=11, weight="bold")
        val_font = ctk.CTkFont(size=12)

        for row_idx, (field_label, field_value) in enumerate(rows):
            pady_val = (10, 4) if row_idx == 0 else (4, 10) if row_idx == len(rows) - 1 else 4
            ctk.CTkLabel(
                meta_card,
                text=f"{field_label}:",
                font=key_font,
                text_color=TEXT_SECONDARY,
                anchor="w",
                width=112,
            ).grid(row=row_idx, column=0, sticky="nw", padx=(14, 8), pady=pady_val)

            ctk.CTkLabel(
                meta_card,
                text=field_value,
                font=val_font,
                text_color=TEXT_PRIMARY,
                anchor="w",
                justify="left",
                wraplength=375,
            ).grid(row=row_idx, column=1, sticky="ew", padx=(0, 14), pady=pady_val)

        # Footer action bar
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=18, pady=(0, 14))

        target_folder = ""
        if local_path is not None and local_path.parent.is_dir():
            target_folder = str(local_path.parent)
        elif expected_path is not None and expected_path.parent.is_dir():
            target_folder = str(expected_path.parent)
        elif fallback_dir and Path(fallback_dir).is_dir():
            target_folder = fallback_dir

        ctk.CTkButton(
            footer,
            text=t("details_open_folder"),
            width=124,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="normal" if target_folder else "disabled",
            command=lambda: self._on_open_folder(target_folder) if target_folder else None,
        ).pack(side="left", padx=(0, 8))

        if spotify_url:
            ctk.CTkButton(
                footer,
                text=t("ctx_open_spotify"),
                width=148,
                height=34,
                fg_color=SPOTIFY_GREEN,
                hover_color=SPOTIFY_GREEN_HOVER,
                text_color="#ffffff",
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda: webbrowser.open(spotify_url),
            ).pack(side="left")

        ctk.CTkButton(
            footer,
            text=t("close"),
            width=96,
            height=34,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._close_dialog,
        ).pack(side="right")

        # Async rounded cover art load
        cover_url = str(track.get("album_art") or track.get("cover_url") or "").strip()
        if cover_url:
            threading.Thread(
                target=self._fetch_cover_worker,
                args=(cover_url,),
                daemon=True,
            ).start()

        self._finalize_modal()

    def _fetch_cover_worker(self, cover_url: str) -> None:
        try:
            with requests.get(cover_url, timeout=8, stream=True) as resp:
                if resp.status_code != 200:
                    return
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=32768):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > MAX_HERO_COVER_BYTES:
                        return
                if not buf:
                    return
            pil_img = _render_rounded_cover(bytes(buf), size=88, radius=12)
            if pil_img is not None:
                self.ui_call(self._apply_cover, pil_img)
        except Exception:
            logger.debug("Track details cover fetch skipped for %s", cover_url, exc_info=True)

    def _apply_cover(self, pil_img: Any) -> None:
        if self._closed:
            return
        try:
            ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(88, 88))
            self._cover_image = ctk_img
            self._art_label.configure(image=ctk_img, text="")
        except Exception:
            logger.debug("Could not apply track details cover.", exc_info=True)


# ══════════════════════════════════════════════════════════════════
# Main Application
# ══════════════════════════════════════════════════════════════════


class SpodoApp(ctk.CTk):
    """Spodo v2.1 flagship desktop window."""

    def __init__(self) -> None:
        super().__init__()
        self.title(t("app_title"))
        self.minsize(800, 600)
        self.configure(fg_color=CANVAS_BG)

        # Load config & apply appearance before building widgets
        self.cfg: dict[str, Any] = load_config()
        ctk.set_appearance_mode(str(self.cfg.get("appearance_mode") or "dark"))

        # Set custom Pillow-drawn Spodo brand icon (safe fallback if PIL missing)
        self._app_icon = _create_app_icon()
        if self._app_icon is not None:
            try:
                self.iconphoto(True, self._app_icon)
            except Exception:
                logger.debug("Could not apply custom window icon.", exc_info=True)

        # Restore clamped window geometry (and maximized state if previously zoomed)
        saved_geom = str(self.cfg.get("window_geometry") or "")
        restored = clamp_geometry(
            saved_geom,
            self.winfo_screenwidth(),
            self.winfo_screenheight(),
            min_w=800,
            min_h=600,
        )
        self.geometry(restored or "1120x780")
        if self.cfg.get("window_maximized"):
            self.after(0, self._restore_maximized)

        # Application state (pure Python track state backed by a single ttk.Treeview)
        self._sp_lock = threading.Lock()
        self.sp_client: SpotifyClient | None = None
        self.current_tracks: list[dict[str, Any]] = []
        self._selected_indices: set[int] = set()
        self._visible_indices: list[int] = []
        self._display_pos_map: dict[int, int] = {}
        self._track_statuses: dict[int, str] = {}
        self._local_track_info: dict[int, dict[str, Any]] = {}
        self._existing_indices: set[int] = set()
        self._upgradeable_indices: set[int] = set()
        self._failed_indices: set[int] = set()
        self._status_filter: str = "all"
        self._active_download_indices: list[int | None] = []
        self._failed_tracks: list[dict[str, Any]] = []
        self._hovered_iid: str | None = None
        self._last_click_toggle: tuple[str, float] | None = None
        self._last_tree_width: int = 0
        self._last_export_dir: Path | None = None
        self._summary_open_dir: Path | None = None
        self.collection_name: str = ""
        self.downloader: Downloader | None = None
        self._hero_cover_image: ctk.CTkImage | None = None

        # Sorting & collapsible log state
        self._sort_key: str | None = None
        self._sort_desc: bool = False
        self._log_expanded: bool = bool(self.cfg.get("log_expanded", True))
        self._unread_log_count: int = 0
        self._unread_error_count: int = 0

        # Centralized async state flags & generation tokens
        self._fetching = False
        self._downloading = False
        self._stopping = False
        self._ffmpeg_downloading = False
        self._rendering = False
        self._logging_in = False
        self._tracks_loaded = False
        self._closing = False

        self._fetch_generation = 0
        self._art_generation = 0
        self._scan_generation = 0

        # Active modal dialog guard
        self._active_dialogs: dict[str, BaseModalDialog] = {}

        # Scheduled after() timer IDs (cancelled on close)
        self._queue_after_id: str | None = None
        self._filter_after_id: str | None = None
        self._eta_after_id: str | None = None

        # Download timing state
        self._download_start_time: float = 0.0
        self._download_done_count: int = 0
        self._download_failed_count: int = 0
        self._download_completed_count: int = 0
        self._download_total_count: int = 0

        # Thread-safe UI callback queue
        self._ui_queue: queue.Queue[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = (
            queue.Queue()
        )

        # Initialize Spotify client
        self._init_spotify_client()

        # Build UI sections (bottom packed first/separately so expand=True track list fills cleanly)
        self._build_top_bar()
        self._build_bottom_bar()
        self._build_input_section()
        self._build_hero_banner()
        self._build_track_list()
        self._bind_shortcuts()
        self._sync_action_states()

        # Start UI queue loop and background startup checks
        self._process_ui_queue()
        threading.Thread(target=self._startup_checks, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _restore_maximized(self) -> None:
        """Restore maximized window state cleanly after initial geometry setup."""
        if self._closing:
            return
        try:
            self.state("zoomed")
        except Exception:
            try:
                self.attributes("-zoomed", True)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Thread-safe UI queue
    # ------------------------------------------------------------------

    def ui_call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Enqueue a UI callable to be executed on the main Tk thread."""
        if self._closing:
            return
        self._ui_queue.put((func, args, kwargs))

    def _process_ui_queue(self) -> None:
        """Drain pending UI callbacks on the main thread."""
        if self._closing:
            return
        try:
            while True:
                func, args, kwargs = self._ui_queue.get_nowait()
                if self._closing:
                    return
                try:
                    func(*args, **kwargs)
                except Exception:
                    logger.exception("Unhandled error in queued UI callback %r", func)
        except queue.Empty:
            pass
        if not self._closing:
            self._queue_after_id = self.after(UI_QUEUE_POLL_MS, self._process_ui_queue)

    def _cancel_timer(self, attr_name: str) -> None:
        """Cancel and clear a tracked ``after()`` timer ID if active."""
        timer_id = getattr(self, attr_name, None)
        if timer_id is not None:
            try:
                self.after_cancel(timer_id)
            except Exception:
                pass
            setattr(self, attr_name, None)

    # ------------------------------------------------------------------
    # Initialization & Startup Checks
    # ------------------------------------------------------------------

    def _init_spotify_client(self) -> SpotifyClient:
        with self._sp_lock:
            self.sp_client = SpotifyClient(
                client_id=str(self.cfg.get("client_id") or ""),
                client_secret=str(self.cfg.get("client_secret") or ""),
                redirect_uri=str(self.cfg.get("redirect_uri") or DEFAULT_REDIRECT_URI),
            )
            return self.sp_client

    def _get_spotify_client(self) -> SpotifyClient:
        with self._sp_lock:
            if self.sp_client is None:
                self.sp_client = SpotifyClient(
                    client_id=str(self.cfg.get("client_id") or ""),
                    client_secret=str(self.cfg.get("client_secret") or ""),
                    redirect_uri=str(self.cfg.get("redirect_uri") or DEFAULT_REDIRECT_URI),
                )
            return self.sp_client

    def _startup_checks(self) -> None:
        """Run session restore, FFmpeg verification, and cookie checks off the UI thread."""
        try:
            sp = self._get_spotify_client()
            if sp.try_restore_session():
                name = sp.get_display_name()
                self.ui_call(self._refresh_login_ui)
                self.ui_call(self._log, t("session_restored", name=name))
        except Exception:
            logger.debug("Spotify session restore failed during startup.", exc_info=True)

        self.ui_call(self._log, t("check_ffmpeg"))
        ffmpeg_needs_download = not find_ffmpeg()
        if ffmpeg_needs_download:
            self.ui_call(self._set_ffmpeg_downloading, True)

        ok = ensure_ffmpeg(on_log=lambda msg: self.ui_call(self._log, msg))

        if ffmpeg_needs_download:
            self.ui_call(self._set_ffmpeg_downloading, False)

        if ok:
            self.ui_call(self._log, t("ffmpeg_available"))
        else:
            self.ui_call(self._log, t("ffmpeg_missing"))

        if not self.cfg.get("music_dir"):
            self.ui_call(self._log, t("music_dir_missing"))

        cookie_src = str(self.cfg.get("cookie_source") or "none").lower()
        if cookie_src == "file":
            cf = str(self.cfg.get("cookie_file") or "")
            if cf and Path(cf).is_file():
                count = get_saved_cookie_count(Path(cf))
                self.ui_call(
                    self._log,
                    t("cookies_loaded_file", name=Path(cf).name, count=count),
                )
            else:
                self.ui_call(self._log, t("cookies_file_missing"))
        elif cookie_src in SUPPORTED_BROWSERS:
            count = get_saved_cookie_count()
            if count > 0:
                self.ui_call(
                    self._log,
                    t("cookies_active_browser", count=count, browser=cookie_src.capitalize()),
                )
            else:
                self.ui_call(
                    self._log,
                    t("cookies_active_browser_none", browser=cookie_src.capitalize()),
                )
        self.ui_call(self._refresh_cookie_badge)

    def _set_ffmpeg_downloading(self, downloading: bool) -> None:
        self._ffmpeg_downloading = downloading
        if downloading:
            self._log(t("ffmpeg_downloading"))
        self._sync_action_states()

    # ------------------------------------------------------------------
    # Centralized Action State Synchronization
    # ------------------------------------------------------------------

    def _sync_action_states(self) -> None:
        """Single source of truth for enabling/disabling buttons and inputs."""
        if self._closing:
            return

        can_fetch = not (self._downloading or self._fetching or self._logging_in)
        self._fetch_btn.configure(
            state="normal" if can_fetch else "disabled",
            text=t("fetching") if self._fetching else t("fetch_btn"),
        )
        self._paste_btn.configure(state="normal" if can_fetch else "disabled")
        self._recent_btn.configure(state="normal" if can_fetch else "disabled")
        self._batch_btn.configure(state="normal" if can_fetch else "disabled")
        self._url_entry.configure(state="normal" if can_fetch else "disabled")
        self._welcome_paste_btn.configure(state="normal" if can_fetch else "disabled")
        self._welcome_recent_btn.configure(state="normal" if can_fetch else "disabled")

        logged_in = bool(self.sp_client and self.sp_client.is_logged_in())
        self._playlists_btn.configure(
            state="normal" if (logged_in and can_fetch) else "disabled",
            text=t("my_playlists"),
        )
        self._liked_btn.configure(
            state="normal" if (logged_in and can_fetch) else "disabled",
            text=t("liked_songs"),
        )
        self._login_btn.configure(
            state="disabled" if self._logging_in else "normal",
            text=t("fetching") if self._logging_in else t("login_spotify"),
        )

        selected_count = len(self._selected_indices)
        can_download = (
            selected_count > 0
            and not self._downloading
            and not self._fetching
            and not self._ffmpeg_downloading
            and not self._rendering
        )
        if self._ffmpeg_downloading:
            self._download_btn.configure(state="disabled", text=t("ffmpeg_downloading"))
        else:
            self._download_btn.configure(
                state="normal" if can_download else "disabled",
                text=t("download_btn"),
            )

        if self._downloading:
            if self._stopping:
                self._stop_btn.configure(state="disabled", text=t("stopping"))
            else:
                self._stop_btn.configure(state="normal", text=t("stop_btn"))
        else:
            self._stop_btn.configure(state="disabled", text=t("stop_btn"))

        can_upgrade = (
            len(self._upgradeable_indices) > 0
            and not self._downloading
            and not self._fetching
            and not self._ffmpeg_downloading
            and not self._rendering
        )
        if can_upgrade:
            self._upgrade_btn.configure(
                text=t("upgrade_btn", count=len(self._upgradeable_indices)),
                state="normal",
            )
            if not self._upgrade_btn.winfo_ismapped():
                self._upgrade_btn.pack(side="left", padx=(0, 8), after=self._stop_btn)
        else:
            self._upgrade_btn.pack_forget()

        can_retry = (
            bool(self._failed_tracks)
            and not self._downloading
            and not self._fetching
            and not self._ffmpeg_downloading
            and not self._rendering
        )
        if can_retry:
            self._retry_btn.configure(
                text=t("retry_failed_btn", count=len(self._failed_tracks)),
                state="normal",
            )
            if not self._retry_btn.winfo_ismapped():
                anchor_btn = (
                    self._upgrade_btn if self._upgrade_btn.winfo_ismapped() else self._stop_btn
                )
                self._retry_btn.pack(side="left", padx=(0, 8), after=anchor_btn)
        else:
            self._retry_btn.pack_forget()

        sel_state = "normal" if (bool(self.current_tracks) and not self._downloading) else "disabled"
        self._select_missing_btn.configure(state=sel_state)
        self._select_all_btn.configure(state=sel_state)
        self._deselect_all_btn.configure(state=sel_state)

        self._export_csv_btn.configure(
            state="normal" if bool(self.current_tracks) else "disabled"
        )

    # ------------------------------------------------------------------
    # Single-Instance Dialog Guard
    # ------------------------------------------------------------------

    def _open_single_dialog(
        self,
        key: str,
        factory: Callable[[Callable[[], None]], BaseModalDialog],
    ) -> BaseModalDialog:
        existing = self._active_dialogs.get(key)
        if existing is not None and not existing._closed:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_force()
                    return existing
            except Exception:
                pass
            self._active_dialogs.pop(key, None)

        def _cleanup() -> None:
            self._active_dialogs.pop(key, None)

        dlg = factory(_cleanup)
        self._active_dialogs[key] = dlg
        return dlg

    # ------------------------------------------------------------------
    # UI Builders — Sleek Header Bar
    # ------------------------------------------------------------------

    def _build_top_bar(self) -> None:
        header_wrap = ctk.CTkFrame(self, fg_color=CARD_BG, corner_radius=0)
        header_wrap.pack(fill="x", padx=0, pady=0)

        # Row 1: Brand badge (left) + Quality Pill, Cookie Pill, Login chip, Theme/History/About/Settings (right)
        row1 = ctk.CTkFrame(header_wrap, fg_color="transparent")
        row1.pack(fill="x", padx=16, pady=(8, 3))

        brand_frame = ctk.CTkFrame(row1, fg_color="transparent")
        brand_frame.pack(side="left")

        ctk.CTkLabel(
            brand_frame,
            text="🎵 Spodo",
            font=ctk.CTkFont(size=21, weight="bold"),
            text_color=TEXT_SUCCESS,
        ).pack(side="left")

        ctk.CTkLabel(
            brand_frame,
            text="v2.1",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=TEXT_SUCCESS,
            fg_color=PILL_BG,
            corner_radius=8,
            padx=7,
            pady=2,
        ).pack(side="left", padx=(8, 0))

        # Right-side action cluster
        right_bar = ctk.CTkFrame(row1, fg_color="transparent")
        right_bar.pack(side="right")

        self._settings_btn = ctk.CTkButton(
            right_bar,
            text="⚙",
            width=34,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=16),
            command=self._open_settings,
        )
        self._settings_btn.pack(side="right", padx=(2, 0))

        self._info_btn = ctk.CTkButton(
            right_bar,
            text="ⓘ",
            width=34,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=15),
            command=self._open_about,
        )
        self._info_btn.pack(side="right", padx=2)

        self._history_btn = ctk.CTkButton(
            right_bar,
            text="📊",
            width=34,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=14),
            command=self._open_history,
        )
        self._history_btn.pack(side="right", padx=2)

        self._theme_btn = ctk.CTkButton(
            right_bar,
            text="",
            width=34,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=14),
            command=self._toggle_theme,
        )
        self._theme_btn.pack(side="right", padx=2)
        self._sync_theme_button()

        # Spotify account controls
        self._logout_btn = ctk.CTkButton(
            right_bar,
            text=t("logout"),
            width=72,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11),
            command=self._logout_spotify,
        )

        self._login_btn = ctk.CTkButton(
            right_bar,
            text=t("login_spotify"),
            width=150,
            height=28,
            corner_radius=14,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._login_spotify,
        )
        self._login_btn.pack(side="right", padx=(4, 6))

        self._login_status_label = ctk.CTkLabel(
            right_bar,
            text=t("public_mode"),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
        )
        self._login_status_label.pack(side="right", padx=(0, 6))

        # Clickable Cookie Status Pill -> opens Settings on YouTube Auth tab
        self._cookie_btn = ctk.CTkButton(
            right_bar,
            text="",
            width=136,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_settings(initial_tab=t("tab_youtube_auth")),
        )
        self._cookie_btn.pack(side="right", padx=(0, 6))
        self._refresh_cookie_badge()

        # Clickable Format / Quality Pill -> opens Settings on Audio & Files tab
        self._quality_btn = ctk.CTkButton(
            right_bar,
            text="",
            width=138,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_settings(initial_tab=t("tab_audio_files")),
        )
        self._quality_btn.pack(side="right", padx=(0, 6))
        self._refresh_quality_pill()

        # Row 2: Compact integrated download folder strip (clickable path + Change folder pill)
        row2 = ctk.CTkFrame(header_wrap, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=(1, 6))

        self._dir_title_label = ctk.CTkLabel(
            row2,
            text=t("download_dir"),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
        )
        self._dir_title_label.pack(side="left")

        self._dir_label = ctk.CTkLabel(
            row2,
            text=self._format_music_dir_label(),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SUCCESS,
            cursor="hand2",
        )
        self._dir_label.pack(side="left", padx=(6, 10))
        self._dir_label.bind("<Button-1>", lambda _e: self._open_download_folder())

        self._change_dir_btn = ctk.CTkButton(
            row2,
            text=t("change_dir"),
            width=100,
            height=24,
            corner_radius=12,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11),
            command=self._change_music_dir,
        )
        self._change_dir_btn.pack(side="left")

        # Subtle 1px divider below header bar
        ctk.CTkFrame(header_wrap, height=1, fg_color=CARD_BORDER, corner_radius=0).pack(
            fill="x", side="bottom"
        )

    def _format_music_dir_label(self) -> str:
        music_dir = str(self.cfg.get("music_dir") or "").strip()
        return truncate_middle(music_dir, 46) if music_dir else t("not_set")

    def _refresh_quality_pill(self) -> None:
        fmt = str(self.cfg.get("output_format") or "mp3")
        bitrate = str(self.cfg.get("bitrate") or "320k")
        workers = int(self.cfg.get("concurrent_downloads") or 2)
        pill_text = f"🎧 {format_quality_pill(fmt, bitrate, workers)}"
        self._quality_btn.configure(text=pill_text)

    def _refresh_cookie_badge(self) -> None:
        src = str(self.cfg.get("cookie_source") or "none").lower()
        cf = str(self.cfg.get("cookie_file") or "")
        if src == "file":
            count = get_saved_cookie_count(Path(cf)) if (cf and Path(cf).is_file()) else 0
        elif src in SUPPORTED_BROWSERS:
            count = get_saved_cookie_count()
        else:
            count = 0

        badge_text, kind = format_cookie_badge(src, cf, count)
        color_map = {
            "ok": TEXT_SUCCESS,
            "warn": TEXT_WARNING,
            "neutral": TEXT_PRIMARY,
        }
        self._cookie_btn.configure(
            text=badge_text,
            text_color=color_map.get(kind, TEXT_PRIMARY),
        )

    def _sync_theme_button(self) -> None:
        cur = ctk.get_appearance_mode().lower()
        self._theme_btn.configure(text="☀️" if cur == "light" else "🌙")

    def _toggle_theme(self) -> None:
        """Toggle directly between Dark and Light mode."""
        cur = ctk.get_appearance_mode().lower()
        new_mode = "light" if cur == "dark" else "dark"
        ctk.set_appearance_mode(new_mode)
        self.cfg["appearance_mode"] = new_mode
        save_config(self.cfg)
        self._sync_theme_button()
        self._refresh_log_tag_colors()
        self._apply_treeview_theme()

    # ------------------------------------------------------------------
    # UI Builders — Input Card
    # ------------------------------------------------------------------

    def _build_input_section(self) -> None:
        card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        card.pack(fill="x", padx=16, pady=(8, 4))

        url_frame = ctk.CTkFrame(card, fg_color="transparent")
        url_frame.pack(fill="x", padx=12, pady=(8, 5))
        url_frame.grid_columnconfigure(0, weight=1)

        self._url_entry = ctk.CTkEntry(
            url_frame,
            placeholder_text=t("url_placeholder"),
            height=38,
            corner_radius=10,
            font=ctk.CTkFont(size=13),
            fg_color=ROW_ALT_BG,
            border_color=CARD_BORDER,
        )
        self._url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._url_entry.bind("<Return>", lambda _e: self._fetch_url())

        self._paste_btn = ctk.CTkButton(
            url_frame,
            text=t("paste_btn"),
            width=88,
            height=38,
            corner_radius=10,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._paste_and_fetch,
        )
        self._paste_btn.grid(row=0, column=1, padx=(0, 6))

        self._recent_btn = ctk.CTkButton(
            url_frame,
            text=t("recent_btn"),
            width=96,
            height=38,
            corner_radius=10,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_recent_urls,
        )
        self._recent_btn.grid(row=0, column=2, padx=(0, 6))

        self._fetch_btn = ctk.CTkButton(
            url_frame,
            text=t("fetch_btn"),
            width=112,
            height=38,
            corner_radius=10,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._fetch_url,
        )
        self._fetch_btn.grid(row=0, column=3)

        # Quick-access chips row (My Playlists, Liked Songs, Batch Multi-URL)
        self._extra_btns = ctk.CTkFrame(card, fg_color="transparent")
        self._extra_btns.pack(fill="x", padx=12, pady=(0, 8))

        self._playlists_btn = ctk.CTkButton(
            self._extra_btns,
            text=t("my_playlists"),
            width=140,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._load_my_playlists,
            state="disabled",
        )
        self._playlists_btn.pack(side="left", padx=(0, 8))

        self._liked_btn = ctk.CTkButton(
            self._extra_btns,
            text=t("liked_songs"),
            width=132,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            command=self._load_liked_songs,
            state="disabled",
        )
        self._liked_btn.pack(side="left", padx=(0, 8))

        self._batch_btn = ctk.CTkButton(
            self._extra_btns,
            text=t("batch_btn"),
            width=102,
            height=28,
            corner_radius=14,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_batch_dialog,
        )
        self._batch_btn.pack(side="left")

    # ------------------------------------------------------------------
    # UI Builders — Collection Hero Banner (hidden in empty state)
    # ------------------------------------------------------------------

    def _build_hero_banner(self) -> None:
        self._hero_slot = ctk.CTkFrame(self, fg_color="transparent", height=0)
        self._hero_slot.pack(fill="x", padx=16, pady=0)

        self._hero_card = ctk.CTkFrame(
            self._hero_slot,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        # Packed into _hero_slot only when tracks are loaded

        # Left: 72x72 artwork tile
        self._hero_art_tile = ctk.CTkFrame(
            self._hero_card,
            width=72,
            height=72,
            fg_color=PILL_BG,
            corner_radius=12,
        )
        self._hero_art_tile.pack_propagate(False)
        self._hero_art_tile.pack(side="left", padx=(12, 14), pady=10)

        self._hero_art_label = ctk.CTkLabel(
            self._hero_art_tile,
            text="🎵",
            font=ctk.CTkFont(size=28),
            text_color=TEXT_SUCCESS,
        )
        self._hero_art_label.pack(expand=True, fill="both")

        # Right: Quick action pills (packed before meta_col so long titles never clip buttons)
        actions = ctk.CTkFrame(self._hero_card, fg_color="transparent")
        actions.pack(side="right", padx=12, pady=10)

        self._export_csv_btn = ctk.CTkButton(
            actions,
            text=t("export_csv_btn"),
            width=118,
            height=30,
            corner_radius=15,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._export_csv,
            state="disabled",
        )
        self._export_csv_btn.pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            actions,
            text=t("open_folder"),
            width=118,
            height=30,
            corner_radius=15,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_music_folder,
        ).pack(side="left")

        # Center: Title + Meta
        meta_col = ctk.CTkFrame(self._hero_card, fg_color="transparent")
        meta_col.pack(side="left", fill="both", expand=True, pady=10)

        self._collection_label = ctk.CTkLabel(
            meta_col,
            text="",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self._collection_label.pack(anchor="w", fill="x")

        self._hero_meta_label = ctk.CTkLabel(
            meta_col,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self._hero_meta_label.pack(anchor="w", pady=(2, 0))

        self._track_count_label = self._hero_meta_label

    def _refresh_hero_meta(self) -> None:
        """Update the Hero Banner subtitle with track count, duration, and local scan stats."""
        if not self.current_tracks:
            self._hero_meta_label.configure(text="")
            return
        meta_text = t(
            "hero_collection_meta",
            count=len(self.current_tracks),
            duration=format_total_duration(self.current_tracks),
        )
        local_count = len(self._existing_indices)
        upgradeable_count = len(self._upgradeable_indices)
        if upgradeable_count > 0:
            missing_count = max(0, len(self.current_tracks) - local_count)
            meta_text = (
                f"{meta_text}  •  "
                f"{t('local_scan_upgrade_meta', local=local_count, upgradeable=upgradeable_count, missing=missing_count)}"
            )
        elif local_count > 0:
            missing_count = max(0, len(self.current_tracks) - local_count)
            meta_text = (
                f"{meta_text}  •  "
                f"{t('local_scan_meta', local=local_count, missing=missing_count)}"
            )
        self._hero_meta_label.configure(text=meta_text)

    def _show_hero_banner(self, name: str, tracks: list[dict[str, Any]]) -> None:
        self._collection_label.configure(text=name)
        self._refresh_hero_meta()
        self._reset_hero_cover_placeholder()
        if not self._hero_card.winfo_ismapped():
            self._hero_card.pack(fill="x", pady=(2, 4))

        # Kick off async rounded cover art fetch
        self._art_generation += 1
        art_gen = self._art_generation
        cover_url = self._find_first_cover_url(tracks)
        if cover_url:
            threading.Thread(
                target=self._fetch_hero_cover_worker,
                args=(art_gen, cover_url),
                daemon=True,
            ).start()

    def _hide_hero_banner(self) -> None:
        self._art_generation += 1
        self._reset_hero_cover_placeholder()
        self._collection_label.configure(text="")
        self._hero_meta_label.configure(text="")
        self._hero_card.pack_forget()
        self._hero_slot.configure(height=0)

    def _reset_hero_cover_placeholder(self) -> None:
        self._hero_cover_image = None
        self._hero_art_label.configure(image="", text="🎵")

    @staticmethod
    def _find_first_cover_url(tracks: list[dict[str, Any]]) -> str:
        for trk in tracks:
            if not isinstance(trk, dict):
                continue
            url = str(trk.get("album_art") or trk.get("cover_url") or "").strip()
            if url:
                return url
        return ""

    def _fetch_hero_cover_worker(self, art_gen: int, cover_url: str) -> None:
        try:
            with requests.get(cover_url, timeout=8, stream=True) as resp:
                if resp.status_code != 200:
                    return
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=32768):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > MAX_HERO_COVER_BYTES:
                        return
                if not buf:
                    return
            pil_img = _render_rounded_cover(bytes(buf), size=72, radius=12)
            if pil_img is not None:
                self.ui_call(self._apply_hero_cover, art_gen, pil_img)
        except Exception:
            logger.debug("Async hero cover fetch skipped for %s", cover_url, exc_info=True)

    def _apply_hero_cover(self, art_gen: int, pil_img: Any) -> None:
        if self._closing or art_gen != self._art_generation:
            return
        try:
            ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(72, 72))
            self._hero_cover_image = ctk_img
            self._hero_art_label.configure(image=ctk_img, text="")
        except Exception:
            logger.debug("Could not apply hero cover CTkImage.", exc_info=True)

    # ------------------------------------------------------------------
    # UI Builders — Track List Card (Toolbar, Treeview, Welcome & Empty)
    # ------------------------------------------------------------------

    def _build_track_list(self) -> None:
        self._track_card = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=12,
        )
        self._track_card.pack(fill="both", expand=True, padx=16, pady=(2, 4))

        # Toolbar: Selection summary + size (left) + Status filter + Search + Missing/All/None (right)
        toolbar = ctk.CTkFrame(self._track_card, fg_color="transparent")
        toolbar.pack(fill="x", padx=12, pady=(6, 4))

        sel_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
        sel_frame.pack(side="right")

        self._selection_label = ctk.CTkLabel(
            toolbar,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SUCCESS,
            anchor="w",
        )
        self._selection_label.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self._status_filter_var = ctk.StringVar(master=self, value=t("filter_status_all"))
        self._status_filter_seg = ctk.CTkSegmentedButton(
            sel_frame,
            values=[
                t("filter_status_all"),
                t("filter_status_missing"),
                t("filter_status_upgrade"),
                t("filter_status_local"),
                t("filter_status_failed"),
            ],
            variable=self._status_filter_var,
            command=self._on_status_filter_change,
            height=28,
            corner_radius=8,
            font=ctk.CTkFont(size=11, weight="bold"),
            selected_color=SPOTIFY_GREEN,
            selected_hover_color=SPOTIFY_GREEN_HOVER,
            unselected_color=PILL_BG,
            unselected_hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self._status_filter_seg.pack(side="left", padx=(0, 6))

        self._filter_entry = ctk.CTkEntry(
            sel_frame,
            placeholder_text=t("filter_placeholder"),
            width=190,
            height=28,
            corner_radius=8,
            font=ctk.CTkFont(size=11),
            fg_color=ROW_ALT_BG,
            border_color=CARD_BORDER,
        )
        self._filter_entry.pack(side="left", padx=(0, 4))
        self._filter_entry.bind("<KeyRelease>", self._schedule_track_filter)

        self._clear_filter_btn = ctk.CTkButton(
            sel_frame,
            text=t("clear_filter"),
            width=28,
            height=28,
            corner_radius=8,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._clear_filter,
        )

        self._select_missing_btn = ctk.CTkButton(
            sel_frame,
            text=t("select_missing"),
            width=82,
            height=28,
            corner_radius=8,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._select_missing,
        )
        self._select_missing_btn.pack(side="left", padx=(4, 4))

        self._select_all_btn = ctk.CTkButton(
            sel_frame,
            text=t("select_all"),
            width=62,
            height=28,
            corner_radius=8,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11),
            command=self._select_all,
        )
        self._select_all_btn.pack(side="left", padx=(0, 4))

        self._deselect_all_btn = ctk.CTkButton(
            sel_frame,
            text=t("deselect_all"),
            width=68,
            height=28,
            corner_radius=8,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11),
            command=self._deselect_all,
        )
        self._deselect_all_btn.pack(side="left")

        # Dedicated body container hosting ONLY ONE active view at a time:
        # _welcome_frame | _tree_frame | _no_match_frame
        self._track_body = ctk.CTkFrame(self._track_card, fg_color="transparent")
        self._track_body.pack(fill="both", expand=True, padx=10, pady=(2, 8))
        self._active_track_view: str = ""

        # --- View 1: Virtualized Borderless ttk.Treeview + CTkScrollbar ---
        self._tree_frame = ctk.CTkFrame(self._track_body, fg_color="transparent")
        self._tree_frame.grid_rowconfigure(0, weight=1)
        self._tree_frame.grid_columnconfigure(0, weight=1)

        self._tree_style = ttk.Style(self)
        try:
            self._tree_style.theme_use("clam")
        except tk.TclError:
            logger.debug("ttk 'clam' theme unavailable; using default theme.")
        self._tree_style.layout(
            "Spodo.Treeview",
            [("Spodo.Treeview.treearea", {"sticky": "nswe"})],
        )

        columns = ("sel", "num", "title", "artist", "album", "duration", "status")
        self._tree = ttk.Treeview(
            self._tree_frame,
            columns=columns,
            show="headings",
            style="Spodo.Treeview",
            selectmode="browse",
        )
        self._tree_scrollbar = ctk.CTkScrollbar(
            self._tree_frame,
            orientation="vertical",
            command=self._tree.yview,
        )
        self._tree.configure(yscrollcommand=self._tree_scrollbar.set)

        self._tree.grid(row=0, column=0, sticky="nsew")
        self._tree_scrollbar.grid(row=0, column=1, sticky="ns", padx=(4, 0))

        # Fixed columns
        self._tree.column(
            "sel",
            width=_TREE_FIXED_WIDTHS["sel"],
            minwidth=38,
            stretch=False,
            anchor="center",
        )
        self._tree.heading("sel", text="☑", anchor="center", command=self._toggle_select_all_visible)

        self._tree.column(
            "num",
            width=_TREE_FIXED_WIDTHS["num"],
            minwidth=44,
            stretch=False,
            anchor="center",
        )
        self._tree.heading("num", text="#", anchor="center", command=self._reset_sort)

        # Proportional flex columns (resized dynamically on <Configure>)
        self._tree.column("title", width=280, minwidth=180, stretch=False, anchor="w")
        self._tree.heading(
            "title",
            text=t("header_title"),
            anchor="w",
            command=lambda: self._toggle_sort("title"),
        )

        self._tree.column("artist", width=200, minwidth=130, stretch=False, anchor="w")
        self._tree.heading(
            "artist",
            text=t("header_artist"),
            anchor="w",
            command=lambda: self._toggle_sort("artist"),
        )

        self._tree.column("album", width=180, minwidth=120, stretch=False, anchor="w")
        self._tree.heading(
            "album",
            text=t("header_album"),
            anchor="w",
            command=lambda: self._toggle_sort("album"),
        )

        self._tree.column(
            "duration",
            width=_TREE_FIXED_WIDTHS["duration"],
            minwidth=72,
            stretch=False,
            anchor="e",
        )
        self._tree.heading(
            "duration",
            text=f"{t('header_duration')}  ",
            anchor="e",
            command=lambda: self._toggle_sort("duration"),
        )

        self._tree.column(
            "status",
            width=_TREE_FIXED_WIDTHS["status"],
            minwidth=48,
            stretch=False,
            anchor="center",
        )
        self._tree.heading("status", text=t("header_status"), anchor="center")

        # Treeview interaction bindings
        self._tree.bind("<Button-1>", self._on_tree_click)
        self._tree.bind("<Double-1>", self._on_tree_double_click)
        self._tree.bind("<space>", self._on_tree_space)
        self._tree.bind("<Motion>", self._on_tree_motion)
        self._tree.bind("<Leave>", self._on_tree_leave)
        self._tree.bind("<Button-3>", self._on_tree_right_click)
        if sys.platform == "darwin":
            self._tree.bind("<Button-2>", self._on_tree_right_click)

        # Responsive column resizing on container configure
        self._tree_frame.bind("<Configure>", self._on_tree_resize)

        self._apply_treeview_theme()

        # --- View 2: Welcoming Empty State ---
        self._welcome_frame = ctk.CTkFrame(self._track_body, fg_color="transparent")

        self._empty_box = ctk.CTkFrame(
            self._welcome_frame,
            fg_color=ROW_ALT_BG,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=16,
        )
        self._empty_box.pack(expand=True, padx=32, pady=20)

        ctk.CTkLabel(
            self._empty_box,
            text="🎵",
            font=ctk.CTkFont(size=40),
            text_color=TEXT_SUCCESS,
        ).pack(pady=(24, 6))

        self._welcome_title_label = ctk.CTkLabel(
            self._empty_box,
            text=t("welcome_title"),
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self._welcome_title_label.pack(padx=32, pady=(0, 6))

        self._empty_label = ctk.CTkLabel(
            self._empty_box,
            text=t("welcome_subtitle"),
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            wraplength=460,
            justify="center",
        )
        self._empty_label.pack(padx=32, pady=(0, 10))

        ctk.CTkLabel(
            self._empty_box,
            text=t("welcome_shortcuts_hint"),
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            fg_color=PILL_BG,
            corner_radius=8,
            padx=12,
            pady=4,
        ).pack(padx=24, pady=(0, 16))

        cta_row = ctk.CTkFrame(self._empty_box, fg_color="transparent")
        cta_row.pack(pady=(0, 24))

        self._welcome_paste_btn = ctk.CTkButton(
            cta_row,
            text=t("welcome_paste_btn"),
            width=180,
            height=36,
            corner_radius=18,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._paste_and_fetch,
        )
        self._welcome_paste_btn.pack(side="left", padx=4)

        self._welcome_recent_btn = ctk.CTkButton(
            cta_row,
            text=t("recent_btn"),
            width=112,
            height=36,
            corner_radius=18,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_recent_urls,
        )
        self._refresh_welcome_recent_button()

        # --- View 3: Filter No-Match State ---
        self._no_match_frame = ctk.CTkFrame(self._track_body, fg_color="transparent")

        self._no_match_label = ctk.CTkLabel(
            self._no_match_frame,
            text="",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_SECONDARY,
            justify="center",
        )
        self._no_match_label.pack(expand=True, padx=24, pady=36)

        # Start in Welcome empty state
        self._set_track_body_view("welcome")

    def _set_track_body_view(self, view: str) -> None:
        """Show exclusively one of 'welcome', 'tree', or 'no_match' inside _track_body."""
        if view == self._active_track_view:
            return
        self._active_track_view = view
        views = {
            "welcome": self._welcome_frame,
            "tree": self._tree_frame,
            "no_match": self._no_match_frame,
        }
        for key, frame in views.items():
            if key != view:
                frame.pack_forget()
        active_frame = views.get(view)
        if active_frame is not None:
            active_frame.pack(fill="both", expand=True)
            if view == "tree":
                self.after_idle(self._sync_tree_column_widths)

    def _apply_treeview_theme(self) -> None:
        """Apply borderless Dark or Light palette to ttk.Treeview and its row tags."""
        is_light = ctk.get_appearance_mode().lower() == "light"
        font_family = "Segoe UI" if sys.platform == "win32" else "Helvetica"
        row_font = (font_family, 10)
        heading_font = (font_family, 10, "bold")

        if is_light:
            bg = "#ffffff"
            alt_bg = "#f8fafc"
            hover_bg = "#eef2ff"
            heading_bg = "#f8fafc"
            heading_hover_bg = "#e2e8f0"
            fg = "#0f172a"
            heading_fg = "#475569"
            unchecked_fg = "#94a3b8"
            local_fg = "#15803d"
            upgrade_fg = "#b45309"
            done_fg = "#15803d"
            downloading_fg = "#b45309"
            failed_fg = "#b91c1c"
            muted_fg = "#64748b"
        else:
            bg = "#131a29"
            alt_bg = "#0f1523"
            hover_bg = "#1b253a"
            heading_bg = "#0f1523"
            heading_hover_bg = "#1b253a"
            fg = "#f8fafc"
            heading_fg = "#94a3b8"
            unchecked_fg = "#64748b"
            local_fg = "#4ade80"
            upgrade_fg = "#f59e0b"
            done_fg = "#22c55e"
            downloading_fg = "#f59e0b"
            failed_fg = "#ef4444"
            muted_fg = "#94a3b8"

        self._tree_style.configure(
            "Spodo.Treeview",
            background=bg,
            fieldbackground=bg,
            foreground=fg,
            bordercolor=bg,
            lightcolor=bg,
            darkcolor=bg,
            borderwidth=0,
            relief="flat",
            rowheight=34,
            font=row_font,
        )
        self._tree_style.map(
            "Spodo.Treeview",
            background=[("selected", hover_bg)],
            foreground=[("selected", fg)],
        )
        self._tree_style.configure(
            "Spodo.Treeview.Heading",
            background=heading_bg,
            foreground=heading_fg,
            bordercolor=heading_bg,
            lightcolor=heading_bg,
            darkcolor=heading_bg,
            borderwidth=0,
            relief="flat",
            padding=(8, 8),
            font=heading_font,
        )
        self._tree_style.map(
            "Spodo.Treeview.Heading",
            background=[("active", heading_hover_bg), ("pressed", heading_hover_bg)],
            foreground=[("active", fg), ("pressed", fg)],
            relief=[("active", "flat"), ("pressed", "flat")],
        )

        # Tag configuration order defines visual precedence (later overrides earlier)
        self._tree.tag_configure("even", background=bg, foreground=fg)
        self._tree.tag_configure("odd", background=alt_bg, foreground=fg)
        self._tree.tag_configure("status_local", foreground=local_fg)
        self._tree.tag_configure("status_upgrade", foreground=upgrade_fg)
        self._tree.tag_configure("unchecked", foreground=unchecked_fg)
        self._tree.tag_configure("status_skipped", foreground=muted_fg)
        self._tree.tag_configure("status_cancelled", foreground=muted_fg)
        self._tree.tag_configure("status_downloading", foreground=downloading_fg)
        self._tree.tag_configure("status_done", foreground=done_fg)
        self._tree.tag_configure("status_failed", foreground=failed_fg)
        self._tree.tag_configure("hover", background=hover_bg)

    def _on_tree_resize(self, event: Any) -> None:
        """Proportionally resize flex columns whenever the treeview container width changes."""
        width = getattr(event, "width", 0)
        self._apply_tree_column_widths(width)

    def _sync_tree_column_widths(self) -> None:
        """Sync treeview flex columns to the current container width on idle."""
        if self._closing:
            return
        try:
            width = self._tree_frame.winfo_width()
        except Exception:
            return
        self._apply_tree_column_widths(width)

    def _apply_tree_column_widths(self, container_width: int) -> None:
        if container_width < 200:
            return
        # Reserve space for vertical CTkScrollbar + padding
        sb_width = 18
        effective_width = max(0, container_width - sb_width)
        if abs(effective_width - self._last_tree_width) < 4:
            return
        self._last_tree_width = effective_width

        avail = max(430, effective_width - _TREE_TOTAL_FIXED_WIDTH - 8)
        title_w = max(180, int(avail * 0.42))
        artist_w = max(130, int(avail * 0.30))
        album_w = max(120, avail - title_w - artist_w)

        self._tree.column("title", width=title_w)
        self._tree.column("artist", width=artist_w)
        self._tree.column("album", width=album_w)

    def _refresh_welcome_recent_button(self) -> None:
        has_recent = bool(normalize_recent_urls(self.cfg.get("recent_urls")))
        if has_recent:
            if not self._welcome_recent_btn.winfo_ismapped():
                self._welcome_recent_btn.pack(side="left", padx=4)
        else:
            self._welcome_recent_btn.pack_forget()

    # ------------------------------------------------------------------
    # UI Builders — Summary Banner, Bottom Bar & Collapsible Activity Log
    # ------------------------------------------------------------------

    def _build_bottom_bar(self) -> None:
        # Outer bottom wrapper holds optional dismissible Summary Banner above Bottom Bar
        self._bottom_wrapper = ctk.CTkFrame(self, fg_color="transparent")
        self._bottom_wrapper.pack(fill="x", side="bottom", padx=0, pady=0)

        # Dismissible Download Summary Banner (packed before _bottom_card when visible)
        self._summary_banner = ctk.CTkFrame(
            self._bottom_wrapper,
            fg_color=BANNER_OK_BG,
            border_width=1,
            border_color=BANNER_OK_BORDER,
            corner_radius=12,
        )

        # Pack right-side actions before left-side text so long paths never clip buttons
        sum_right = ctk.CTkFrame(self._summary_banner, fg_color="transparent")
        sum_right.pack(side="right", padx=10, pady=8)

        self._summary_open_btn = ctk.CTkButton(
            sum_right,
            text=t("open_folder"),
            width=112,
            height=28,
            corner_radius=8,
            fg_color=PILL_BG,
            hover_color=PILL_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._open_summary_folder,
        )
        self._summary_open_btn.pack(side="left", padx=(0, 6))

        self._summary_retry_btn = ctk.CTkButton(
            sum_right,
            text="",
            width=128,
            height=28,
            corner_radius=8,
            fg_color="#d97706",
            hover_color="#b45309",
            text_color="#ffffff",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._retry_failed,
        )

        self._summary_dismiss_btn = ctk.CTkButton(
            sum_right,
            text=t("dismiss_btn"),
            width=28,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._hide_summary_banner,
        )
        self._summary_dismiss_btn.pack(side="right", padx=(4, 0))

        sum_left = ctk.CTkFrame(self._summary_banner, fg_color="transparent")
        sum_left.pack(side="left", fill="x", expand=True, padx=14, pady=8)

        self._summary_title_label = ctk.CTkLabel(
            sum_left,
            text="",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_SUCCESS,
            anchor="w",
        )
        self._summary_title_label.pack(anchor="w", fill="x")

        self._summary_stats_label = ctk.CTkLabel(
            sum_left,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self._summary_stats_label.pack(anchor="w", fill="x")

        # Main bottom card surface
        self._bottom_card = ctk.CTkFrame(self._bottom_wrapper, fg_color=CARD_BG, corner_radius=0)
        self._bottom_card.pack(fill="x", side="bottom", padx=0, pady=0)

        ctk.CTkFrame(self._bottom_card, height=1, fg_color=CARD_BORDER, corner_radius=0).pack(
            fill="x"
        )

        # Row 1: Left action buttons + Right spacious expanding progress area
        row1 = ctk.CTkFrame(self._bottom_card, fg_color="transparent")
        row1.pack(fill="x", padx=16, pady=(9, 4))

        left_actions = ctk.CTkFrame(row1, fg_color="transparent")
        left_actions.pack(side="left")

        self._download_btn = ctk.CTkButton(
            left_actions,
            text=t("download_btn"),
            width=172,
            height=38,
            corner_radius=10,
            fg_color=SPOTIFY_GREEN,
            hover_color=SPOTIFY_GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._start_download,
            state="disabled",
        )
        self._download_btn.pack(side="left")

        self._stop_btn = ctk.CTkButton(
            left_actions,
            text=t("stop_btn"),
            width=96,
            height=38,
            corner_radius=10,
            fg_color="#c0392b",
            hover_color="#e74c3c",
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._stop_download,
            state="disabled",
        )
        self._stop_btn.pack(side="left", padx=8)

        self._upgrade_btn = ctk.CTkButton(
            left_actions,
            text="",
            width=145,
            height=38,
            corner_radius=10,
            fg_color="#4f46e5",
            hover_color="#4338ca",
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._upgrade_existing_tracks,
        )

        self._retry_btn = ctk.CTkButton(
            left_actions,
            text="",
            width=145,
            height=38,
            corner_radius=10,
            fg_color="#d97706",
            hover_color="#b45309",
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._retry_failed,
        )

        progress_area = ctk.CTkFrame(row1, fg_color="transparent")
        progress_area.pack(side="right", fill="x", expand=True, padx=(20, 0))

        self._progress_label = ctk.CTkLabel(
            progress_area,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            anchor="e",
        )
        self._progress_label.pack(fill="x", anchor="e", pady=(0, 3))

        self._progress_bar = ctk.CTkProgressBar(
            progress_area,
            width=320,
            height=11,
            corner_radius=6,
            progress_color=SPOTIFY_GREEN,
        )
        self._progress_bar.pack(fill="x")
        self._progress_bar.set(0)

        # Row 2: Collapsible Activity Log Drawer header strip
        log_hdr = ctk.CTkFrame(self._bottom_card, fg_color="transparent")
        log_hdr.pack(fill="x", padx=16, pady=(2, 4))

        self._log_toggle_btn = ctk.CTkButton(
            log_hdr,
            text=t("log_hide") if self._log_expanded else t("log_show"),
            width=145,
            height=24,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            anchor="w",
            command=self._toggle_log_drawer,
        )
        self._log_toggle_btn.pack(side="left")

        self._log_badge_label = ctk.CTkLabel(
            log_hdr,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_WARNING,
        )
        self._log_badge_label.pack(side="left", padx=(6, 0))

        self._clear_log_btn = ctk.CTkButton(
            log_hdr,
            text=t("clear_log"),
            width=74,
            height=24,
            corner_radius=8,
            fg_color="transparent",
            hover_color=PILL_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=11),
            command=self._clear_log,
        )
        self._clear_log_btn.pack(side="right")

        # Row 3: Color-coded log viewer
        self._log_box = ctk.CTkTextbox(
            self._bottom_card,
            height=110,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color=LOG_BG,
            text_color=LOG_TEXT,
            border_width=1,
            border_color=CARD_BORDER,
            corner_radius=8,
            state="disabled",
            wrap="word",
        )
        if self._log_expanded:
            self._log_box.pack(fill="x", padx=16, pady=(0, 10))
        self._refresh_log_tag_colors()

    def _toggle_log_drawer(self) -> None:
        self._log_expanded = not self._log_expanded
        self.cfg["log_expanded"] = self._log_expanded
        save_config(self.cfg)

        if self._log_expanded:
            self._log_toggle_btn.configure(text=t("log_hide"))
            self._unread_log_count = 0
            self._unread_error_count = 0
            self._log_badge_label.configure(text="")
            self._log_box.pack(fill="x", padx=16, pady=(0, 10))
            self._log_box.see("end")
        else:
            self._log_toggle_btn.configure(text=t("log_show"))
            self._log_box.pack_forget()

    def _show_summary_banner(
        self,
        completed: int,
        skipped: int,
        failed: int,
        *,
        cancelled: bool = False,
        upgraded: int = 0,
    ) -> None:
        self._summary_open_dir = None
        downloaded_fresh = max(0, completed - skipped - upgraded)
        stats_text = build_summary_text(
            downloaded_fresh,
            skipped,
            failed,
            cancelled=cancelled,
            upgraded=upgraded,
        )

        if cancelled:
            bg, border, title_color = BANNER_WARN_BG, BANNER_WARN_BORDER, TEXT_WARNING
            title_text = f"⏹  {t('summary_title_cancelled')}"
        elif failed > 0:
            if completed > 0:
                bg, border, title_color = BANNER_WARN_BG, BANNER_WARN_BORDER, TEXT_WARNING
            else:
                bg, border, title_color = BANNER_ERR_BG, BANNER_ERR_BORDER, TEXT_ERROR
            title_text = f"⚠️  {t('summary_title_warn')}"
        else:
            bg, border, title_color = BANNER_OK_BG, BANNER_OK_BORDER, TEXT_SUCCESS
            title_text = f"✅  {t('summary_title_done')}"

        self._summary_banner.configure(fg_color=bg, border_color=border)
        self._summary_title_label.configure(text=title_text, text_color=title_color)
        self._summary_stats_label.configure(text=stats_text)

        if failed > 0:
            self._summary_retry_btn.configure(text=t("retry_failed_btn", count=failed))
            if not self._summary_retry_btn.winfo_ismapped():
                self._summary_retry_btn.pack(
                    side="left",
                    padx=(0, 6),
                    before=self._summary_dismiss_btn,
                )
        else:
            self._summary_retry_btn.pack_forget()

        if not self._summary_banner.winfo_ismapped():
            self._summary_banner.pack(
                fill="x",
                padx=16,
                pady=(2, 6),
                before=self._bottom_card,
            )

    def _show_export_banner(self, count: int, target_path: Path) -> None:
        """Display a dismissible confirmation banner pointing to the exported CSV folder."""
        self._last_export_dir = target_path.parent
        self._summary_open_dir = target_path.parent
        self._summary_banner.configure(fg_color=BANNER_OK_BG, border_color=BANNER_OK_BORDER)
        self._summary_title_label.configure(
            text=f"📄  CSV Exported ({count} tracks)",
            text_color=TEXT_SUCCESS,
        )
        self._summary_stats_label.configure(
            text=f"Saved to: {truncate_middle(str(target_path), 84)}"
        )
        self._summary_retry_btn.pack_forget()

        if not self._summary_banner.winfo_ismapped():
            self._summary_banner.pack(
                fill="x",
                padx=16,
                pady=(2, 6),
                before=self._bottom_card,
            )

    def _hide_summary_banner(self) -> None:
        self._summary_open_dir = None
        self._summary_banner.pack_forget()

    def _refresh_log_tag_colors(self) -> None:
        """Configure color tags on the underlying Tk Text widget for the current theme."""
        is_light = ctk.get_appearance_mode().lower() == "light"
        palette = {
            "error": "#b91c1c" if is_light else "#f87171",
            "warning": "#b45309" if is_light else "#fbbf24",
            "success": "#15803d" if is_light else "#4ade80",
            "info": "#0f172a" if is_light else "#cbd5e1",
        }
        try:
            textbox = self._log_box._textbox
            for tag_name, color in palette.items():
                textbox.tag_config(tag_name, foreground=color)
        except AttributeError:
            pass

    # ------------------------------------------------------------------
    # Keyboard Shortcuts
    # ------------------------------------------------------------------

    def _bind_shortcuts(self) -> None:
        self.bind("<Control-f>", self._shortcut_focus_filter)
        self.bind("<Control-F>", self._shortcut_focus_filter)
        self.bind("<Control-l>", self._shortcut_focus_url)
        self.bind("<Control-L>", self._shortcut_focus_url)
        self.bind("<Control-Shift-V>", self._shortcut_paste_fetch)
        self.bind("<Control-Shift-v>", self._shortcut_paste_fetch)
        self.bind("<Control-a>", self._shortcut_select_all)
        self.bind("<Control-A>", self._shortcut_select_all)
        self.bind("<Control-Shift-A>", self._shortcut_deselect_all)
        self.bind("<Control-Shift-a>", self._shortcut_deselect_all)
        self.bind("<Escape>", self._shortcut_escape)
        self.bind("<Control-comma>", lambda _e: self._open_settings())

    def _is_text_input_focused(self) -> bool:
        focused = self.focus_get()
        if focused is None:
            return False
        cls_name = focused.winfo_class().lower()
        return cls_name in ("entry", "text", "tentry")

    def _shortcut_focus_filter(self, _event: Any) -> str:
        self._filter_entry.focus_set()
        self._filter_entry.select_range(0, "end")
        return "break"

    def _shortcut_focus_url(self, _event: Any) -> str:
        if str(self._url_entry.cget("state")) != "disabled":
            self._url_entry.focus_set()
            self._url_entry.select_range(0, "end")
        return "break"

    def _shortcut_paste_fetch(self, _event: Any) -> str:
        self._paste_and_fetch()
        return "break"

    def _shortcut_select_all(self, _event: Any) -> str | None:
        if self._is_text_input_focused():
            return None
        if self.current_tracks and not self._downloading:
            self._select_all()
            return "break"
        return None

    def _shortcut_deselect_all(self, _event: Any) -> str | None:
        if self._is_text_input_focused():
            return None
        if self.current_tracks and not self._downloading:
            self._deselect_all()
            return "break"
        return None

    def _shortcut_escape(self, _event: Any) -> str | None:
        if self._filter_entry.get().strip():
            self._clear_filter()
            return "break"
        return None

    # ------------------------------------------------------------------
    # Spotify Login / Logout
    # ------------------------------------------------------------------

    def _login_spotify(self) -> None:
        if self._logging_in:
            return
        if not has_valid_spotify_credentials(self.cfg):
            redirect_uri = str(self.cfg.get("redirect_uri") or DEFAULT_REDIRECT_URI)
            self._open_single_dialog(
                "login_help",
                lambda cleanup: SpotifyLoginHelpDialog(
                    self,
                    redirect_uri=redirect_uri,
                    on_open_settings=lambda: self._open_settings(
                        initial_tab=t("tab_spotify_theme")
                    ),
                    on_close=cleanup,
                ),
            )
            return

        self._logging_in = True
        self._sync_action_states()
        self._log(t("oauth_starting_log"))
        threading.Thread(target=self._login_worker, daemon=True).start()

    def _login_worker(self) -> None:
        sp = self._get_spotify_client()
        redirect_uri = str(self.cfg.get("redirect_uri") or DEFAULT_REDIRECT_URI)
        try:
            sp.login_oauth()
            name = sp.get_display_name()
            self.ui_call(self._on_login_finished, True, name, "")
        except Exception as exc:
            friendly = map_oauth_error(exc, redirect_uri)
            self.ui_call(self._on_login_finished, False, "", friendly)

    def _on_login_finished(self, ok: bool, display_name: str, error_msg: str) -> None:
        self._logging_in = False
        if ok:
            self._refresh_login_ui()
            self._log(t("login_ok", name=display_name))
        else:
            self._log(t("login_error_log", error=error_msg))
        self._sync_action_states()

    def _logout_spotify(self) -> None:
        sp = self._get_spotify_client()
        sp.logout()
        self._refresh_login_ui()
        self._sync_action_states()
        self._log(t("public_mode"))

    def _refresh_login_ui(self) -> None:
        if self.sp_client and self.sp_client.is_logged_in():
            name = self.sp_client.get_display_name()
            self._login_status_label.configure(
                text=t("logged_in_as", name=name),
                text_color=TEXT_SUCCESS,
            )
            self._login_btn.pack_forget()
            self._logout_btn.pack(side="right", padx=(4, 6), before=self._login_status_label)
        else:
            self._login_status_label.configure(
                text=t("public_mode"),
                text_color=TEXT_SECONDARY,
            )
            self._logout_btn.pack_forget()
            self._login_btn.pack(side="right", padx=(4, 6), before=self._login_status_label)
        self._sync_action_states()

    # ------------------------------------------------------------------
    # Download Folder Management & CSV Export
    # ------------------------------------------------------------------

    def _change_music_dir(self) -> None:
        new_dir = filedialog.askdirectory(
            parent=self,
            title=t("select_folder_dialog"),
            initialdir=self.cfg.get("music_dir") or str(Path.home()),
        )
        if new_dir:
            self.cfg["music_dir"] = new_dir
            save_config(self.cfg)
            self._dir_label.configure(text=self._format_music_dir_label())
            self._log(t("dir_changed_log", path=new_dir))
            if self.current_tracks:
                self._scan_local_library_async()

    def _open_directory(self, target: str) -> None:
        """Open *target* directory in the operating system's native file explorer."""
        try:
            if sys.platform == "win32":
                os.startfile(target)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["xdg-open", target])
        except Exception as exc:
            self._log(t("open_folder_error_log", error=exc))

    def _open_summary_folder(self) -> None:
        """Open the folder referenced by the active summary banner (CSV export or download)."""
        if self._summary_open_dir is not None and self._summary_open_dir.is_dir():
            self._open_directory(str(self._summary_open_dir))
            return
        self._open_music_folder()

    def _open_download_folder(self) -> None:
        """Open the active or configured download folder in the OS file explorer."""
        self._open_music_folder()

    def _open_music_folder(self) -> None:
        """Open the latest output folder or configured download folder in the OS file explorer."""
        target: str | None = None
        if (
            self.downloader
            and self.downloader.last_output_dir
            and self.downloader.last_output_dir.is_dir()
        ):
            target = str(self.downloader.last_output_dir)
        elif self.cfg.get("music_dir") and Path(self.cfg["music_dir"]).is_dir():
            target = str(self.cfg["music_dir"])

        if not target:
            self._log(t("no_music_dir_warn"))
            return

        self._open_directory(target)

    def _export_csv(self) -> None:
        if not self.current_tracks:
            return
        safe_stem = "".join(
            ch for ch in (self.collection_name or "spodo_tracks") if ch.isalnum() or ch in " -_."
        ).strip() or "spodo_tracks"
        target = filedialog.asksaveasfilename(
            parent=self,
            title=t("export_csv_title"),
            initialdir=self.cfg.get("music_dir") or str(Path.home()),
            initialfile=f"{safe_stem}.csv",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not target:
            return
        try:
            written = export_tracks_csv(self.current_tracks, target)
            target_path = Path(target)
            self._log(t("export_csv_done", count=written, path=target))
            self._show_export_banner(written, target_path)
        except Exception as exc:
            self._log(t("fetch_error_log", error=exc))

    # ------------------------------------------------------------------
    # Settings, About & Recent URLs Dialogs
    # ------------------------------------------------------------------

    def _open_settings(self, initial_tab: str | None = None) -> None:
        dlg = self._open_single_dialog(
            "settings",
            lambda cleanup: SettingsDialog(
                self,
                self.cfg,
                self._on_settings_saved,
                on_close=cleanup,
                initial_tab=initial_tab,
            ),
        )
        if initial_tab and isinstance(dlg, SettingsDialog):
            dlg.select_tab(initial_tab)

    def _open_about(self) -> None:
        self._open_single_dialog(
            "about",
            lambda cleanup: AboutDialog(self, on_close=cleanup),
        )

    def _open_history(self) -> None:
        self._open_single_dialog(
            "download_history",
            lambda cleanup: DownloadHistoryDialog(
                self,
                on_open_dir=self._open_directory,
                on_close=cleanup,
            ),
        )

    def _open_batch_dialog(self) -> None:
        if self._downloading or self._fetching:
            return
        self._open_single_dialog(
            "batch_urls",
            lambda cleanup: BatchUrlDialog(
                self,
                on_submit=self._fetch_batch_urls,
                on_close=cleanup,
            ),
        )

    def _open_track_details(self, orig_idx: int) -> None:
        if not (0 <= orig_idx < len(self.current_tracks)):
            return
        track = self.current_tracks[orig_idx]
        music_dir = str(self.cfg.get("music_dir") or "").strip()
        expected_path: Path | None = None
        if music_dir:
            try:
                expected_path = get_track_expected_path(
                    track,
                    music_dir=music_dir,
                    folder_name=self.collection_name,
                    output_format=str(self.cfg.get("output_format") or "mp3"),
                    filename_template=str(
                        self.cfg.get("filename_template") or DEFAULT_FILENAME_TEMPLATE
                    ),
                    create_subfolder=bool(self.cfg.get("create_subfolder", True)),
                )
            except Exception:
                expected_path = None

        local_info = self._local_track_info.get(orig_idx)
        is_local = orig_idx in self._existing_indices or bool(local_info)
        if not is_local and expected_path is not None:
            try:
                is_local = expected_path.is_file() and expected_path.stat().st_size > 1024
            except OSError:
                is_local = False

        # Replace any previously open TrackDetailsDialog so inspecting another track updates immediately
        existing = self._active_dialogs.pop("track_details", None)
        if existing is not None and not existing._closed:
            existing._close_dialog()

        self._open_single_dialog(
            "track_details",
            lambda cleanup: TrackDetailsDialog(
                self,
                track,
                expected_path=expected_path,
                fallback_dir=music_dir,
                is_local=is_local,
                on_open_folder=self._open_directory,
                local_info=local_info,
                on_close=cleanup,
            ),
        )

    def _open_recent_urls(self) -> None:
        if self._downloading or self._fetching:
            return
        self._open_single_dialog(
            "recent_urls",
            lambda cleanup: RecentUrlsDialog(
                self,
                list(self.cfg.get("recent_urls") or []),
                on_select=self._load_recent_url,
                on_clear=self._clear_recent_urls,
                on_close=cleanup,
            ),
        )

    def _load_recent_url(self, url: str) -> None:
        if not url or self._downloading or self._fetching:
            return
        self._url_entry.delete(0, "end")
        self._url_entry.insert(0, url)
        self._fetch_url()

    def _clear_recent_urls(self) -> None:
        self.cfg["recent_urls"] = []
        save_config(self.cfg)
        self._refresh_welcome_recent_button()

    def _on_settings_saved(self, edited: dict[str, Any]) -> None:
        """Merge only edited keys into config and apply updated theme/credentials/pills."""
        creds_changed = (
            self.sp_client is None
            or edited.get("client_id", "") != self.sp_client.client_id
            or edited.get("client_secret", "") != self.sp_client.client_secret
            or edited.get("redirect_uri", "") != self.sp_client.redirect_uri
        )
        self.cfg.update(edited)
        save_config(self.cfg)

        new_mode = str(self.cfg.get("appearance_mode") or "dark")
        ctk.set_appearance_mode(new_mode)
        self._sync_theme_button()
        self._refresh_log_tag_colors()
        self._apply_treeview_theme()

        if creds_changed:
            self._init_spotify_client()
            self._refresh_login_ui()

        self._refresh_quality_pill()
        self._refresh_cookie_badge()
        self._update_selection_status()
        if self.current_tracks:
            self._scan_local_library_async()
        self._log(t("settings_saved_log"))

    # ------------------------------------------------------------------
    # URL Paste & Fetch
    # ------------------------------------------------------------------

    def _paste_and_fetch(self) -> None:
        """Extract a Spotify URL from clipboard text and fetch immediately if found."""
        if self._downloading or self._fetching:
            return
        try:
            clip = self.clipboard_get().strip()
        except Exception:
            self._log(t("clipboard_empty_warn"))
            return
        if not clip:
            self._log(t("clipboard_empty_warn"))
            return

        extracted = extract_spotify_url(clip)
        self._url_entry.delete(0, "end")
        if extracted:
            self._url_entry.insert(0, extracted)
            self._fetch_url()
        else:
            self._url_entry.insert(0, clip)
            self._log(t("clipboard_no_url_warn"))

    def _fetch_url(self) -> None:
        if self._downloading or self._fetching:
            return
        raw_input = self._url_entry.get().strip()
        if not raw_input:
            self._log(t("enter_url_warn"))
            return

        url = extract_spotify_url(raw_input) or raw_input
        if url != raw_input:
            self._url_entry.delete(0, "end")
            self._url_entry.insert(0, url)

        self._fetch_generation += 1
        gen = self._fetch_generation
        self._fetching = True
        self._sync_action_states()
        self._log(t("fetching_url_log", url=url))
        threading.Thread(target=self._fetch_worker, args=(gen, url), daemon=True).start()

    def _fetch_worker(self, gen: int, url: str) -> None:
        sp = self._get_spotify_client()
        try:
            name, tracks = sp.fetch_from_url(url)
            warning = getattr(sp, "last_fetch_warning", None)
            self.ui_call(self._on_fetch_success, gen, url, name, tracks, warning)
        except Exception as exc:
            self.ui_call(self._on_fetch_error, gen, str(exc))

    def _on_fetch_success(
        self,
        gen: int,
        url: str,
        name: str,
        tracks: list[dict[str, Any]],
        warning: str | None,
    ) -> None:
        if gen != self._fetch_generation:
            return
        self._fetching = False
        if not self._downloading:
            if extract_spotify_url(url):
                cover_url = self._find_first_cover_url(tracks)
                record_recent_url(self.cfg, url, name, len(tracks), cover_url)
                save_config(self.cfg)
                self._refresh_welcome_recent_button()

            self._populate_tracks(name, tracks)
            self._log(t("tracks_loaded_log", count=len(tracks), name=name))
            if warning:
                self._log(f"⚠️ {warning}")
        self._sync_action_states()

    def _on_fetch_error(self, gen: int, error_msg: str) -> None:
        if gen != self._fetch_generation:
            return
        self._fetching = False
        self._log(t("fetch_error_log", error=error_msg))
        self._sync_action_states()

    # ------------------------------------------------------------------
    # Batch Multi-URL Fetch & Deduplication (v2.1)
    # ------------------------------------------------------------------

    def _fetch_batch_urls(self, urls: list[str]) -> None:
        if not urls or self._downloading or self._fetching:
            return
        self._fetch_generation += 1
        gen = self._fetch_generation
        self._fetching = True
        self._sync_action_states()
        self._log(t("batch_fetching_log", count=len(urls)))
        threading.Thread(
            target=self._batch_fetch_worker,
            args=(gen, list(urls)),
            daemon=True,
        ).start()

    def _batch_fetch_worker(self, gen: int, urls: list[str]) -> None:
        sp = self._get_spotify_client()
        ok_sources: list[str] = []
        merged_tracks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_keys: set[tuple[str, str]] = set()

        for url in urls:
            if self._closing:
                return
            try:
                name, tracks = sp.fetch_from_url(url)
                ok_sources.append(name or url)
                for trk in tracks:
                    if not isinstance(trk, dict):
                        continue
                    tid = str(trk.get("id") or "").strip()
                    if tid:
                        if tid in seen_ids:
                            continue
                        seen_ids.add(tid)
                    else:
                        fallback_key = (
                            str(trk.get("artists") or "").strip().casefold(),
                            str(trk.get("name") or "").strip().casefold(),
                        )
                        if fallback_key in seen_keys:
                            continue
                        seen_keys.add(fallback_key)
                    merged_tracks.append(trk)
            except Exception as exc:
                self.ui_call(
                    self._log,
                    t("fetch_error_log", error=f"{truncate_middle(url, 40)}: {exc}"),
                )

        self.ui_call(self._on_batch_fetch_complete, gen, ok_sources, merged_tracks)

    def _on_batch_fetch_complete(
        self,
        gen: int,
        ok_sources: list[str],
        merged_tracks: list[dict[str, Any]],
    ) -> None:
        if gen != self._fetch_generation:
            return
        self._fetching = False
        if not self._downloading:
            if ok_sources:
                batch_name = f"Batch ({len(ok_sources)} links)"
                self._populate_tracks(batch_name, merged_tracks)
                self._log(
                    t(
                        "batch_done_log",
                        tracks=len(merged_tracks),
                        sources=len(ok_sources),
                    )
                )
            else:
                self._log(t("batch_no_urls"))
        self._sync_action_states()

    # ------------------------------------------------------------------
    # My Playlists / Liked Songs
    # ------------------------------------------------------------------

    def _load_my_playlists(self) -> None:
        if self._downloading or self._fetching:
            return
        self._fetch_generation += 1
        gen = self._fetch_generation
        self._fetching = True
        self._sync_action_states()
        self._log(t("loading_playlists_log"))
        threading.Thread(target=self._playlists_worker, args=(gen,), daemon=True).start()

    def _playlists_worker(self, gen: int) -> None:
        sp = self._get_spotify_client()
        try:
            playlists = sp.get_user_playlists()
            self.ui_call(self._on_playlists_loaded, gen, playlists, "")
        except Exception as exc:
            self.ui_call(self._on_playlists_loaded, gen, [], str(exc))

    def _on_playlists_loaded(
        self,
        gen: int,
        playlists: list[dict[str, Any]],
        error_msg: str,
    ) -> None:
        if gen != self._fetch_generation:
            return
        self._fetching = False
        self._sync_action_states()
        if error_msg:
            self._log(t("playlist_error_log", error=error_msg))
            return
        if not playlists:
            self._log(t("no_playlists_found_log"))
            return
        self._log(t("playlists_found_log", count=len(playlists)))
        self._open_single_dialog(
            "playlist_picker",
            lambda cleanup: PlaylistPickerDialog(
                self,
                playlists,
                self._on_playlist_picked,
                on_close=cleanup,
            ),
        )

    def _on_playlist_picked(self, playlist: dict[str, Any]) -> None:
        url = str(playlist.get("url") or "").strip()
        if url:
            self._url_entry.delete(0, "end")
            self._url_entry.insert(0, url)
            self._fetch_url()

    def _load_liked_songs(self) -> None:
        if self._downloading or self._fetching:
            return
        self._fetch_generation += 1
        gen = self._fetch_generation
        self._fetching = True
        self._sync_action_states()
        self._log(t("loading_liked_log"))
        threading.Thread(target=self._liked_worker, args=(gen,), daemon=True).start()

    def _liked_worker(self, gen: int) -> None:
        sp = self._get_spotify_client()
        try:
            name, tracks = sp.get_liked_songs()
            self.ui_call(self._on_liked_loaded, gen, name, tracks, "")
        except Exception as exc:
            self.ui_call(self._on_liked_loaded, gen, "", [], str(exc))

    def _on_liked_loaded(
        self,
        gen: int,
        name: str,
        tracks: list[dict[str, Any]],
        error_msg: str,
    ) -> None:
        if gen != self._fetch_generation:
            return
        self._fetching = False
        if error_msg:
            self._log(t("playlist_error_log", error=error_msg))
        elif not self._downloading:
            self._populate_tracks(name, tracks)
            self._log(t("liked_loaded_log", count=len(tracks)))
        self._sync_action_states()

    # ------------------------------------------------------------------
    # Track List Population & Instant Virtualized Treeview Rendering
    # ------------------------------------------------------------------

    def _populate_tracks(self, name: str, tracks: list[dict[str, Any]]) -> None:
        self._cancel_timer("_filter_after_id")
        self._hide_summary_banner()

        self.collection_name = name
        self.current_tracks = list(tracks)
        self._selected_indices = set(range(len(self.current_tracks)))
        self._visible_indices = []
        self._display_pos_map = {}
        self._track_statuses = {}
        self._local_track_info = {}
        self._existing_indices = set()
        self._upgradeable_indices = set()
        self._failed_indices = set()
        self._status_filter = "all"
        self._status_filter_var.set(t("filter_status_all"))
        self._scan_generation += 1
        self._active_download_indices = []
        self._failed_tracks = []
        self._hovered_iid = None
        self._last_click_toggle = None
        self._tracks_loaded = True
        self._rendering = False
        self._sort_key = None
        self._sort_desc = False
        self._refresh_sort_headers()

        self._filter_entry.delete(0, "end")
        self._clear_filter_btn.pack_forget()

        if not self.current_tracks:
            existing = self._tree.get_children()
            if existing:
                self._tree.delete(*existing)
            self._hide_hero_banner()
            self._empty_label.configure(text=t("no_tracks_found"))
            self._set_track_body_view("welcome")
            self._selection_label.configure(text="")
            self._update_sel_heading()
            self._sync_action_states()
            return

        self._show_hero_banner(name, self.current_tracks)
        self._refresh_tree_items()
        try:
            self._tree.yview_moveto(0)
        except Exception:
            pass
        self._sync_action_states()
        self._scan_local_library_async()

    def _scan_local_library_async(self) -> None:
        """Scan target output folder in a daemon thread to detect local & upgradeable tracks."""
        if self._closing or not self.current_tracks:
            return
        music_dir = str(self.cfg.get("music_dir") or "").strip()
        if not music_dir:
            if self._existing_indices or self._upgradeable_indices or self._local_track_info:
                self._local_track_info = {}
                self._existing_indices = set()
                self._upgradeable_indices = set()
                self._refresh_hero_meta()
                self._refresh_tree_items()
                self._sync_action_states()
            return

        self._scan_generation += 1
        gen = self._scan_generation
        tracks_snapshot = list(self.current_tracks)
        folder_name = self.collection_name
        output_format = str(self.cfg.get("output_format") or "mp3")
        bitrate = str(self.cfg.get("bitrate") or "320k")
        filename_template = str(
            self.cfg.get("filename_template") or DEFAULT_FILENAME_TEMPLATE
        )
        create_subfolder = bool(self.cfg.get("create_subfolder", True))

        def _worker() -> None:
            try:
                local_info = scan_local_tracks(
                    tracks_snapshot,
                    music_dir,
                    folder_name=folder_name,
                    output_format=output_format,
                    bitrate=bitrate,
                    filename_template=filename_template,
                    create_subfolder=create_subfolder,
                )
            except Exception:
                logger.debug("Local library scan failed.", exc_info=True)
                local_info = {}
            self.ui_call(self._on_local_scan_complete, gen, local_info)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_local_scan_complete(
        self, gen: int, local_info: dict[int, dict[str, Any]]
    ) -> None:
        if self._closing or gen != self._scan_generation:
            return
        prev_existing = self._existing_indices
        prev_upgradeable = self._upgradeable_indices
        self._local_track_info = dict(local_info)
        self._existing_indices = set(local_info.keys())
        self._upgradeable_indices = {
            idx for idx, info in local_info.items() if info.get("upgradeable")
        }
        self._refresh_hero_meta()

        if self._status_filter != "all":
            self._refresh_tree_items()
        else:
            changed = (prev_existing ^ self._existing_indices) | (
                prev_upgradeable ^ self._upgradeable_indices
            )
            for orig_idx in changed:
                self._update_single_row_visual(orig_idx)

        self._sync_action_states()

    def _resolve_track_display_status(self, orig_idx: int) -> tuple[str, str]:
        """Return (visual_status, status_icon) combining runtime state and local-disk scan."""
        runtime_status = self._track_statuses.get(orig_idx, "pending")
        if runtime_status == "pending":
            if orig_idx in self._upgradeable_indices:
                return "upgrade", _TRACK_STATUS_ICON["upgrade"]
            if orig_idx in self._existing_indices:
                return "local", _TRACK_STATUS_ICON["local"]
        return runtime_status, _TRACK_STATUS_ICON.get(runtime_status, "")

    @staticmethod
    def _compute_row_tags(
        display_pos: int,
        is_selected: bool,
        status: str,
        *,
        hovered: bool = False,
    ) -> tuple[str, ...]:
        tags: list[str] = ["odd" if display_pos % 2 == 1 else "even"]
        if status == "local":
            tags.append("status_local")
        elif status == "upgrade":
            tags.append("status_upgrade")
        if not is_selected:
            tags.append("unchecked")
        if status == "upgraded":
            tags.append("status_done")
        elif status in ("downloading", "done", "failed", "skipped", "cancelled"):
            tags.append(f"status_{status}")
        if hovered:
            tags.append("hover")
        return tuple(tags)

    def _update_single_row_visual(self, orig_idx: int) -> None:
        """O(1) visual update for a single Treeview row (selection, status, and hover tags)."""
        iid = str(orig_idx)
        if not self._tree.exists(iid):
            return
        is_sel = orig_idx in self._selected_indices
        status, status_icon = self._resolve_track_display_status(orig_idx)
        display_pos = self._display_pos_map.get(orig_idx, 0)
        hovered = self._hovered_iid == iid
        self._tree.set(iid, "sel", "☑" if is_sel else "☐")
        self._tree.set(iid, "status", status_icon)
        self._tree.item(
            iid,
            tags=self._compute_row_tags(display_pos, is_sel, status, hovered=hovered),
        )

    def _refresh_tree_items(self) -> None:
        """Rebuild visible Treeview rows in a single smooth pass matching sort + text/status filter."""
        query = self._filter_entry.get().strip()
        existing = self._tree.get_children()
        if existing:
            self._tree.delete(*existing)
        self._hovered_iid = None

        if not self.current_tracks:
            self._visible_indices = []
            self._display_pos_map = {}
            self._set_track_body_view("welcome")
            self._update_sel_heading()
            self._update_selection_status()
            return

        ordered_indices = sort_track_indices(self.current_tracks, self._sort_key, self._sort_desc)
        if query:
            visible_set = set(filter_track_indices(self.current_tracks, query))
            text_filtered = [idx for idx in ordered_indices if idx in visible_set]
        else:
            text_filtered = ordered_indices

        self._visible_indices = filter_tracks_by_status(
            text_filtered,
            self._existing_indices,
            self._failed_indices,
            self._status_filter,
            upgradeable_indices=self._upgradeable_indices,
        )

        self._display_pos_map = {
            orig_idx: pos for pos, orig_idx in enumerate(self._visible_indices)
        }

        if not self._visible_indices and (query or self._status_filter != "all"):
            empty_msg = (
                t("no_matching_tracks", query=query)
                if query
                else f"No {self._status_filter} tracks found."
            )
            self._no_match_label.configure(text=empty_msg)
            self._set_track_body_view("no_match")
            self._update_sel_heading()
            self._update_selection_status()
            return

        tree_insert = self._tree.insert
        tracks = self.current_tracks
        selected = self._selected_indices
        statuses = self._track_statuses
        existing_set = self._existing_indices
        upgradeable_set = self._upgradeable_indices
        icons = _TRACK_STATUS_ICON
        local_icon = icons["local"]
        upgrade_icon = icons["upgrade"]
        compute_tags = self._compute_row_tags

        for display_pos, orig_idx in enumerate(self._visible_indices):
            trk = tracks[orig_idx]
            is_sel = orig_idx in selected
            runtime_status = statuses.get(orig_idx, "pending")
            if runtime_status == "pending":
                if orig_idx in upgradeable_set:
                    vis_status = "upgrade"
                    vis_icon = upgrade_icon
                elif orig_idx in existing_set:
                    vis_status = "local"
                    vis_icon = local_icon
                else:
                    vis_status = "pending"
                    vis_icon = ""
            else:
                vis_status = runtime_status
                vis_icon = icons.get(runtime_status, "")
            tree_insert(
                "",
                "end",
                iid=str(orig_idx),
                values=(
                    "☑" if is_sel else "☐",
                    orig_idx + 1,
                    str(trk.get("name") or "Unknown"),
                    str(trk.get("artists") or "Unknown"),
                    str(trk.get("album") or ""),
                    f"{format_duration(trk.get('duration_ms'))}  ",
                    vis_icon,
                ),
                tags=compute_tags(display_pos, is_sel, vis_status, hovered=False),
            )

        self._set_track_body_view("tree")
        self._update_sel_heading()
        self._update_selection_status()

    # ------------------------------------------------------------------
    # Column Sorting, Filtering, Selection, Hover & Context Menu
    # ------------------------------------------------------------------

    def _toggle_sort(self, sort_key: str) -> None:
        """Cycle column sort state: asc (▲) -> desc (▼) -> original."""
        if not self.current_tracks:
            return
        if self._sort_key != sort_key:
            self._sort_key = sort_key
            self._sort_desc = False
        elif not self._sort_desc:
            self._sort_desc = True
        else:
            self._sort_key = None
            self._sort_desc = False

        self._refresh_sort_headers()
        self._refresh_tree_items()

    def _reset_sort(self) -> None:
        if self._sort_key is None:
            return
        self._sort_key = None
        self._sort_desc = False
        self._refresh_sort_headers()
        self._refresh_tree_items()

    def _refresh_sort_headers(self) -> None:
        base_labels = {
            "title": t("header_title"),
            "artist": t("header_artist"),
            "album": t("header_album"),
            "duration": t("header_duration"),
        }
        for key, label in base_labels.items():
            suffix = "  " if key == "duration" else ""
            if self._sort_key == key:
                arrow = " ▼" if self._sort_desc else " ▲"
                self._tree.heading(key, text=f"{label}{arrow}{suffix}")
            else:
                self._tree.heading(key, text=f"{label}{suffix}")

    def _update_sel_heading(self) -> None:
        if not self._visible_indices:
            self._tree.heading("sel", text="☑")
            return
        all_vis_selected = all(idx in self._selected_indices for idx in self._visible_indices)
        self._tree.heading("sel", text="☑" if all_vis_selected else "☐")

    def _toggle_select_all_visible(self) -> None:
        """Toggle selection of all currently visible tracks when clicking the ☑ heading."""
        if self._downloading or not self._visible_indices:
            return
        if all(idx in self._selected_indices for idx in self._visible_indices):
            self._deselect_all()
        else:
            self._select_all()

    def _toggle_track_selection(self, iid: str) -> None:
        if self._downloading:
            return
        try:
            orig_idx = int(iid)
        except ValueError:
            return
        if not (0 <= orig_idx < len(self.current_tracks)):
            return
        if orig_idx in self._selected_indices:
            self._selected_indices.discard(orig_idx)
        else:
            self._selected_indices.add(orig_idx)
        self._update_single_row_visual(orig_idx)
        self._update_sel_heading()
        self._update_selection_status()
        self._sync_action_states()

    def _on_tree_click(self, event: Any) -> str | None:
        region = self._tree.identify_region(event.x, event.y)
        if region != "cell":
            return None
        iid = self._tree.identify_row(event.y)
        if not iid:
            return None
        self._tree.focus_set()
        self._tree.focus(iid)
        self._toggle_track_selection(iid)
        self._last_click_toggle = (iid, time.monotonic())
        return "break"

    def _on_tree_double_click(self, event: Any) -> str | None:
        region = self._tree.identify_region(event.x, event.y)
        if region != "cell":
            return None
        iid = self._tree.identify_row(event.y)
        if not iid:
            return None
        try:
            orig_idx = int(iid)
        except ValueError:
            return None
        if not (0 <= orig_idx < len(self.current_tracks)):
            return None

        # Undo the first click's toggle if this double-click immediately followed a single click
        if (
            self._last_click_toggle is not None
            and self._last_click_toggle[0] == iid
            and (time.monotonic() - self._last_click_toggle[1]) <= 0.6
        ):
            self._toggle_track_selection(iid)
            self._last_click_toggle = None

        self._tree.focus(iid)
        self._open_track_details(orig_idx)
        return "break"

    def _on_tree_space(self, _event: Any) -> str | None:
        iid = self._tree.focus()
        if not iid:
            return None
        self._toggle_track_selection(iid)
        return "break"

    def _on_tree_motion(self, event: Any) -> None:
        region = self._tree.identify_region(event.x, event.y)
        iid = self._tree.identify_row(event.y) if region == "cell" else ""
        new_hover = iid or None
        if new_hover == self._hovered_iid:
            return
        prev = self._hovered_iid
        self._hovered_iid = new_hover
        if prev is not None and self._tree.exists(prev):
            self._update_single_row_visual(int(prev))
        if new_hover is not None and self._tree.exists(new_hover):
            self._update_single_row_visual(int(new_hover))

    def _on_tree_leave(self, _event: Any) -> None:
        prev = self._hovered_iid
        if prev is None:
            return
        self._hovered_iid = None
        if self._tree.exists(prev):
            self._update_single_row_visual(int(prev))

    def _on_tree_right_click(self, event: Any) -> str | None:
        iid = self._tree.identify_row(event.y)
        if not iid:
            return None
        try:
            orig_idx = int(iid)
        except ValueError:
            return None
        if not (0 <= orig_idx < len(self.current_tracks)):
            return None
        self._tree.focus(iid)
        self._show_track_context_menu(orig_idx, event)
        return "break"

    def _on_status_filter_change(self, display_val: str) -> None:
        """Apply status pill filter (All / Missing / Upgrade / Local / Failed) to the track table."""
        label_map = {
            t("filter_status_all"): "all",
            t("filter_status_missing"): "missing",
            t("filter_status_upgrade"): "upgrade",
            t("filter_status_local"): "local",
            t("filter_status_failed"): "failed",
        }
        new_filter = label_map.get(display_val, "all")
        if new_filter == self._status_filter:
            return
        self._status_filter = new_filter
        self._refresh_tree_items()

    def _schedule_track_filter(self, _event: Any = None) -> None:
        """Debounce track list filtering to keep typing responsive on large playlists."""
        query = self._filter_entry.get().strip()
        if query:
            if not self._clear_filter_btn.winfo_ismapped():
                self._clear_filter_btn.pack(
                    side="left",
                    padx=(0, 4),
                    before=self._select_missing_btn,
                )
        else:
            self._clear_filter_btn.pack_forget()

        self._cancel_timer("_filter_after_id")
        self._filter_after_id = self.after(FILTER_DEBOUNCE_MS, self._apply_track_filter)

    def _clear_filter(self) -> None:
        self._cancel_timer("_filter_after_id")
        self._filter_entry.delete(0, "end")
        self._clear_filter_btn.pack_forget()
        self._apply_track_filter()

    def _apply_track_filter(self) -> None:
        """Apply current filter and active sort order to the Treeview."""
        self._filter_after_id = None
        self._refresh_tree_items()

    def _update_selection_status(self) -> None:
        total = len(self.current_tracks)
        if total == 0:
            self._selection_label.configure(text="")
            return

        selected_tracks = [
            self.current_tracks[idx]
            for idx in self._selected_indices
            if 0 <= idx < total
        ]
        visible_count = len(self._visible_indices)
        dur_str = format_total_duration(selected_tracks)
        size_mb = estimate_download_size_mb(
            selected_tracks,
            str(self.cfg.get("output_format") or "mp3"),
            str(self.cfg.get("bitrate") or "320k"),
        )
        size_str = format_size_estimate(size_mb)
        dur_meta = f"{dur_str} • {size_str}" if size_str else dur_str

        if self._filter_entry.get().strip() or self._status_filter != "all":
            text = t(
                "selected_status_filtered",
                selected=len(selected_tracks),
                total=total,
                visible=visible_count,
                duration=dur_meta,
            )
        else:
            text = t(
                "selected_status",
                selected=len(selected_tracks),
                total=total,
                duration=dur_meta,
            )
        self._selection_label.configure(text=text)

    def _select_missing(self) -> None:
        """Select only visible tracks not yet downloaded on disk and deselect local ones."""
        if self._downloading or not self.current_tracks:
            return
        for orig_idx in self._visible_indices:
            should_select = orig_idx not in self._existing_indices
            currently_selected = orig_idx in self._selected_indices
            if should_select and not currently_selected:
                self._selected_indices.add(orig_idx)
                self._update_single_row_visual(orig_idx)
            elif not should_select and currently_selected:
                self._selected_indices.discard(orig_idx)
                self._update_single_row_visual(orig_idx)
        self._update_sel_heading()
        self._update_selection_status()
        self._sync_action_states()

    def _select_all(self) -> None:
        if self._downloading or not self.current_tracks:
            return
        for orig_idx in self._visible_indices:
            if orig_idx not in self._selected_indices:
                self._selected_indices.add(orig_idx)
                self._update_single_row_visual(orig_idx)
        self._update_sel_heading()
        self._update_selection_status()
        self._sync_action_states()

    def _deselect_all(self) -> None:
        if self._downloading or not self.current_tracks:
            return
        for orig_idx in self._visible_indices:
            if orig_idx in self._selected_indices:
                self._selected_indices.discard(orig_idx)
                self._update_single_row_visual(orig_idx)
        self._update_sel_heading()
        self._update_selection_status()
        self._sync_action_states()

    def _select_only_artist(self, primary_artist: str) -> None:
        if self._downloading or not primary_artist or not self.current_tracks:
            return
        needle = primary_artist.strip().casefold()
        new_selected: set[int] = set()
        for orig_idx, trk in enumerate(self.current_tracks):
            artists_str = str(trk.get("artists") or "")
            row_primary = artists_str.split(",", 1)[0].strip().casefold()
            if row_primary == needle:
                new_selected.add(orig_idx)
        changed = self._selected_indices ^ new_selected
        self._selected_indices = new_selected
        for orig_idx in changed:
            self._update_single_row_visual(orig_idx)
        self._update_sel_heading()
        self._update_selection_status()
        self._sync_action_states()

    def _copy_to_clipboard(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except Exception:
            logger.debug("Clipboard copy failed.", exc_info=True)

    def _show_track_context_menu(self, orig_idx: int, event: Any) -> None:
        """Open a right-click context menu with single-track and metadata actions."""
        track = self.current_tracks[orig_idx]
        artists = str(track.get("artists") or "Unknown")
        name = str(track.get("name") or "Unknown")
        primary_artist = artists.split(",", 1)[0].strip()
        track_id = str(track.get("id") or "").strip()
        spotify_url = f"https://open.spotify.com/track/{track_id}" if track_id else ""

        is_light = ctk.get_appearance_mode().lower() == "light"
        menu = tk.Menu(
            self,
            tearoff=0,
            bg="#ffffff" if is_light else "#131a29",
            fg="#0f172a" if is_light else "#f8fafc",
            activebackground=SPOTIFY_GREEN,
            activeforeground="#ffffff",
            disabledforeground="#94a3b8" if is_light else "#64748b",
            borderwidth=1,
            relief="solid",
        )

        can_single = not (
            self._downloading
            or self._fetching
            or self._ffmpeg_downloading
            or self._rendering
        )
        menu.add_command(
            label=t("ctx_track_details"),
            command=lambda: self._open_track_details(orig_idx),
        )
        menu.add_command(
            label=t("ctx_download_single"),
            state="normal" if can_single else "disabled",
            command=lambda: self._start_download(tracks_override=[track]),
        )
        menu.add_command(
            label=t("ctx_select_artist"),
            state="normal" if (not self._downloading and bool(primary_artist)) else "disabled",
            command=lambda: self._select_only_artist(primary_artist),
        )
        menu.add_separator()
        menu.add_command(
            label=t("ctx_copy_title"),
            command=lambda: self._copy_to_clipboard(f"{artists} - {name}"),
        )
        if spotify_url:
            menu.add_command(
                label=t("ctx_copy_link"),
                command=lambda: self._copy_to_clipboard(spotify_url),
            )
            menu.add_command(
                label=t("ctx_open_spotify"),
                command=lambda: webbrowser.open(spotify_url),
            )

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------
    # Download Lifecycle, Progress, Per-Row Status, & ETA
    # ------------------------------------------------------------------

    def _resolve_indices_for_tracks(self, tracks: list[dict[str, Any]]) -> list[int | None]:
        """Map a download track list back to original indices in self.current_tracks."""
        by_obj = {id(trk): idx for idx, trk in enumerate(self.current_tracks)}
        by_id: dict[str, int] = {}
        for idx, trk in enumerate(self.current_tracks):
            tid = str(trk.get("id") or "")
            if tid and tid not in by_id:
                by_id[tid] = idx

        resolved: list[int | None] = []
        for trk in tracks:
            match = by_obj.get(id(trk))
            if match is None:
                tid = str(trk.get("id") or "")
                match = by_id.get(tid) if tid else None
            resolved.append(match)
        return resolved

    def _start_download(
        self,
        tracks_override: list[dict[str, Any]] | None = None,
        *,
        upgrade_override: bool | None = None,
    ) -> None:
        if self._downloading or self._ffmpeg_downloading or self._rendering:
            return

        if not self.cfg.get("music_dir"):
            self._log(t("select_dir_first_warn"))
            self._change_music_dir()
            if not self.cfg.get("music_dir"):
                return

        if tracks_override is not None:
            selected = list(tracks_override)
            target_indices = self._resolve_indices_for_tracks(selected)
        else:
            selected_indices = sorted(
                idx for idx in self._selected_indices if 0 <= idx < len(self.current_tracks)
            )
            selected = [self.current_tracks[idx] for idx in selected_indices]
            target_indices = list(selected_indices)

        if not selected:
            self._log(t("select_track_warn"))
            return

        self._hide_summary_banner()

        for orig_idx in target_indices:
            if orig_idx is not None:
                self._track_statuses[orig_idx] = "pending"
                self._update_single_row_visual(orig_idx)

        self._active_download_indices = target_indices
        self._downloading = True
        self._stopping = False
        self._failed_tracks = []
        self._download_start_time = time.monotonic()
        self._download_completed_count = 0
        self._download_failed_count = 0
        self._download_done_count = 0
        self._download_total_count = len(selected)

        self._progress_bar.set(0)
        _, init_label = compute_download_progress(0, 0, len(selected), cancelled=False)
        self._progress_label.configure(text=init_label)
        self._log(t("download_started_log", count=len(selected), name=self.collection_name))
        self._sync_action_states()
        self._schedule_eta_tick()

        use_upgrade = (
            bool(self.cfg.get("upgrade_existing", False))
            if upgrade_override is None
            else bool(upgrade_override)
        )

        self.downloader = Downloader(
            music_dir=str(self.cfg["music_dir"]),
            output_format=str(self.cfg.get("output_format") or "mp3"),
            bitrate=str(self.cfg.get("bitrate") or "320k"),
            cookie_source=str(self.cfg.get("cookie_source") or "none"),
            cookie_file=str(self.cfg.get("cookie_file") or ""),
            concurrent_workers=int(self.cfg.get("concurrent_downloads") or 2),
            export_m3u8=bool(self.cfg.get("export_m3u8", True)),
            filename_template=str(
                self.cfg.get("filename_template") or DEFAULT_FILENAME_TEMPLATE
            ),
            create_subfolder=bool(self.cfg.get("create_subfolder", True)),
            skip_existing=bool(self.cfg.get("skip_existing", True)),
            embed_lyrics=bool(self.cfg.get("embed_lyrics", True)),
            save_lrc=bool(self.cfg.get("save_lrc", False)),
            normalize_audio=bool(self.cfg.get("normalize_audio", False)),
            speed_limit=str(self.cfg.get("speed_limit") or "unlimited"),
            upgrade_existing=use_upgrade,
            replace_old_format=bool(self.cfg.get("replace_old_format", True)),
        )

        threading.Thread(
            target=self._download_worker,
            args=(selected, self.collection_name),
            daemon=True,
        ).start()

    def _upgrade_existing_tracks(self) -> None:
        """Upgrade all locally detected tracks eligible for higher quality or target format."""
        if self._downloading or self._fetching or self._ffmpeg_downloading or self._rendering:
            return
        tracks_to_upgrade = [
            self.current_tracks[i]
            for i in sorted(self._upgradeable_indices)
            if 0 <= i < len(self.current_tracks)
        ]
        if not tracks_to_upgrade:
            return
        self._log(t("upgrade_started_log", count=len(tracks_to_upgrade)))
        self._start_download(tracks_override=tracks_to_upgrade, upgrade_override=True)

    def _retry_failed(self) -> None:
        """Retry downloading only the tracks that failed in the previous run."""
        if not self._failed_tracks or self._downloading:
            return
        tracks_to_retry = list(self._failed_tracks)
        self._log(t("retrying_failed_log", count=len(tracks_to_retry)))
        self._start_download(tracks_override=tracks_to_retry)

    def _download_worker(self, tracks: list[dict[str, Any]], name: str) -> None:
        completed_notified = False
        try:
            assert self.downloader is not None
            self.downloader.download_tracks(
                tracks,
                name,
                on_log=lambda msg: self.ui_call(self._log, msg),
                on_progress=lambda c, f, tot: self.ui_call(self._update_progress, c, f, tot),
                on_complete=lambda c, f, tot: self.ui_call(
                    self._on_download_complete, c, f, tot
                ),
                on_track_status=lambda idx, status, detail="": self.ui_call(
                    self._on_track_status, idx, status, detail
                ),
            )
            completed_notified = True
        except Exception as exc:
            logger.exception("Unexpected error during download worker execution")
            self.ui_call(self._log, f"❌ Unexpected download error: {exc}")
        finally:
            if not completed_notified:
                self.ui_call(
                    self._on_download_complete,
                    self._download_completed_count,
                    self._download_failed_count,
                    len(tracks),
                )

    def _stop_download(self) -> None:
        if self.downloader and self._downloading and not self._stopping:
            self._stopping = True
            self.downloader.cancel()
            self._log(t("stopping"))
            self._sync_action_states()

    def _on_track_status(self, track_index: int, status: str, _detail: str = "") -> None:
        if 0 <= track_index < len(self._active_download_indices):
            orig_idx = self._active_download_indices[track_index]
            if orig_idx is not None:
                self._track_statuses[orig_idx] = status
                if status == "failed":
                    self._failed_indices.add(orig_idx)
                elif status == "upgraded":
                    self._failed_indices.discard(orig_idx)
                    self._upgradeable_indices.discard(orig_idx)
                    self._existing_indices.add(orig_idx)
                elif status in ("done", "skipped"):
                    self._failed_indices.discard(orig_idx)
                    self._existing_indices.add(orig_idx)
                self._update_single_row_visual(orig_idx)

    def _schedule_eta_tick(self) -> None:
        self._cancel_timer("_eta_after_id")
        if self._downloading and not self._closing:
            self._eta_after_id = self.after(ETA_TICK_MS, self._on_eta_tick)

    def _on_eta_tick(self) -> None:
        self._eta_after_id = None
        if not self._downloading or self._closing:
            return
        self._render_progress_label(
            self._download_completed_count,
            self._download_failed_count,
            self._download_total_count,
            cancelled=self._stopping,
        )
        self._schedule_eta_tick()

    def _render_progress_label(
        self,
        completed: int,
        failed: int,
        total: int,
        *,
        cancelled: bool = False,
        finished: bool = False,
    ) -> None:
        progress, base_label = compute_download_progress(
            completed,
            failed,
            total,
            cancelled=cancelled,
        )
        self._progress_bar.set(progress)

        elapsed = max(0.0, time.monotonic() - self._download_start_time)
        done_for_eta = total if finished else (completed + failed)
        eta_text = format_eta(elapsed, done_for_eta, total)
        full_label = f"{base_label}  •  {eta_text}" if eta_text else base_label
        self._progress_label.configure(text=full_label)

    def _update_progress(self, completed: int, failed: int, total: int) -> None:
        self._download_completed_count = completed
        self._download_failed_count = failed
        self._download_done_count = completed + failed
        self._download_total_count = total
        cancelled = bool(self.downloader and self.downloader.is_cancelled)
        self._render_progress_label(completed, failed, total, cancelled=cancelled)

    def _on_download_complete(self, completed: int, failed: int, total: int) -> None:
        self._cancel_timer("_eta_after_id")
        self._downloading = False
        self._stopping = False
        self._download_completed_count = completed
        self._download_failed_count = failed
        self._download_done_count = completed + failed
        self._download_total_count = total

        cancelled = bool(self.downloader and self.downloader.is_cancelled)
        self._render_progress_label(
            completed,
            failed,
            total,
            cancelled=cancelled,
            finished=True,
        )

        if self.downloader and self.downloader.failed_tracks:
            self._failed_tracks = list(self.downloader.failed_tracks)
        else:
            self._failed_tracks = []

        skipped = int(getattr(self.downloader, "last_skipped_count", 0) or 0)
        upgraded = int(getattr(self.downloader, "last_upgraded_count", 0) or 0)
        fresh_downloaded = max(0, completed - skipped - upgraded)
        self._show_summary_banner(
            completed=completed,
            skipped=skipped,
            failed=failed,
            cancelled=cancelled,
            upgraded=upgraded,
        )

        if completed > 0 or failed > 0:
            try:
                out_dir = ""
                if self.downloader and self.downloader.last_output_dir:
                    out_dir = str(self.downloader.last_output_dir)
                elif self.cfg.get("music_dir"):
                    out_dir = str(self.cfg["music_dir"])
                record_download_history(
                    collection_name=self.collection_name or "Downloads",
                    output_format=str(self.cfg.get("output_format") or "mp3"),
                    bitrate=str(self.cfg.get("bitrate") or "320k"),
                    downloaded=fresh_downloaded + upgraded,
                    skipped=skipped,
                    failed=failed,
                    output_dir=out_dir,
                    cancelled=cancelled,
                )
            except Exception:
                logger.debug("Could not record download history.", exc_info=True)

        if self.cfg.get("notify_on_complete", True) and not cancelled:
            try:
                self.bell()
            except Exception:
                pass

        if self.current_tracks:
            self._scan_local_library_async()
            if self._status_filter in ("failed", "upgrade"):
                self._refresh_tree_items()

        self._sync_action_states()

    # ------------------------------------------------------------------
    # Color-Coded Log Box (capped to MAX_LOG_LINES)
    # ------------------------------------------------------------------

    @staticmethod
    def _classify_log_tag(text: str) -> str:
        lower = text.lower()
        if "❌" in text or "⛔" in text or "error:" in lower:
            return "error"
        if "⚠️" in text or "warning" in lower:
            return "warning"
        if "✅" in text:
            return "success"
        return "info"

    def _log(self, message: str) -> None:
        if self._closing:
            return
        cleaned = strip_ansi(str(message))
        tag = self._classify_log_tag(cleaned)

        self._log_box.configure(state="normal")
        try:
            self._log_box._textbox.insert("end", cleaned + "\n", tag)
        except AttributeError:
            self._log_box.insert("end", cleaned + "\n")

        try:
            line_count = int(self._log_box.index("end-1c").split(".")[0])
            if line_count > MAX_LOG_LINES:
                excess = line_count - MAX_LOG_LINES
                self._log_box.delete("1.0", f"{excess + 1}.0")
        except Exception:
            pass

        self._log_box.see("end")
        self._log_box.configure(state="disabled")

        if not self._log_expanded:
            self._unread_log_count += 1
            if tag in ("error", "warning"):
                self._unread_error_count += 1
            if self._unread_error_count > 0:
                self._log_badge_label.configure(
                    text=f"• {self._unread_error_count} alert(s) ({self._unread_log_count} new)",
                    text_color=TEXT_WARNING,
                )
            else:
                self._log_badge_label.configure(
                    text=f"• {self._unread_log_count} new",
                    text_color=TEXT_SECONDARY,
                )

    def _clear_log(self) -> None:
        """Clear all entries from the log viewer."""
        self._log_box.configure(state="normal")
        self._log_box.delete("1.0", "end")
        self._log_box.configure(state="disabled")
        self._unread_log_count = 0
        self._unread_error_count = 0
        self._log_badge_label.configure(text="")

    # ------------------------------------------------------------------
    # Clean Shutdown & Window Geometry Persistence
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if self._downloading:
            confirmed = messagebox.askyesno(
                t("confirm_close_title"),
                t("confirm_close_message"),
                parent=self,
            )
            if not confirmed:
                return
            if self.downloader:
                self.downloader.cancel()

        self._closing = True
        self._cancel_timer("_queue_after_id")
        self._cancel_timer("_filter_after_id")
        self._cancel_timer("_eta_after_id")

        try:
            win_state = self.state()
            is_zoomed = win_state == "zoomed"
            self.cfg["window_maximized"] = is_zoomed
            if win_state == "normal":
                self.cfg["window_geometry"] = self.geometry()
            save_config(self.cfg)
        except Exception:
            logger.debug("Could not persist window geometry on close.", exc_info=True)

        self.destroy()


# ══════════════════════════════════════════════════════════════════
# Entrypoint
# ══════════════════════════════════════════════════════════════════


def main() -> None:
    setup_logging()
    app = SpodoApp()
    app.mainloop()


if __name__ == "__main__":
    main()
