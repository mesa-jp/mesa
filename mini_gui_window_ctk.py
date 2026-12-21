"""
MeSA (Medical SOAP Assistant) - Compact miniGUI Window (Phase 2B).

Independent CTkToplevel window for in-consultation / home-visit continuous
recording without covering the electronic medical record (EMR).

Design notes:
  - Supports two layouts sharing identical state & controls:
      * "vertical"   (default, 3 compact rows: env/counts, timer/volume, buttons)
      * "horizontal" (single compact bar: env | counts | timer+volume | buttons)
  - Separate Start / Stop buttons prevent accidental double-tap mistakes
    (global hotkey Ctrl+Alt+R provides toggle operation).
  - Clicking the window close button (X) invokes `on_restore` instead of
    exiting the application so users cannot accidentally terminate a visit
    session.
  - Stopping a recording intentionally stays in miniGUI (no auto-restore).
"""

from __future__ import annotations

import math
import tkinter as tk
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import customtkinter as ctk

from app_paths import get_app_icon_path
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"
VALID_LAYOUTS = ("vertical", "horizontal")

VERTICAL_SIZE = (296, 134)
HORIZONTAL_SIZE = (600, 58)


def _app_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=DEFAULT_JP_FONT, size=size, weight=weight)


@dataclass(frozen=True)
class EnvPalette:
    label: str
    bg: str
    border: str
    text: str
    dot: str


def get_env_palette(environment: str, mode: Optional[str] = None) -> EnvPalette:
    """Return consistent visual styling for TEST / PRODUCTION / UNCONFIGURED."""
    env_upper = str(environment or "").upper()
    if env_upper == "PRODUCTION":
        return EnvPalette(
            label="本番",
            bg=ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_BG, mode),
            border=ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_BORDER, mode),
            text=ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_TEXT, mode),
            dot=ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_DOT, mode),
        )
    if env_upper == "TEST":
        return EnvPalette(
            label="テスト",
            bg=ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_BG, mode),
            border=ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_BORDER, mode),
            text=ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_TEXT, mode),
            dot=ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_DOT, mode),
        )
    return EnvPalette(
        label="未設定",
        bg=ui_theme.resolve_color(ui_theme.ENV_UNSET_BADGE_BG, mode),
        border=ui_theme.resolve_color(ui_theme.ENV_UNSET_BADGE_BORDER, mode),
        text=ui_theme.resolve_color(ui_theme.ENV_UNSET_BADGE_TEXT, mode),
        dot=ui_theme.resolve_color(ui_theme.ENV_UNSET_BADGE_DOT, mode),
    )


def format_counts_text(
    prod_count: int,
    test_count: int,
    *,
    compact: bool = False,
) -> str:
    """Format saved recording counts cleanly for vertical or horizontal layout."""
    p = max(0, int(prod_count))
    t = max(0, int(test_count))
    if compact:
        return f"本{p}/テ{t}"
    return f"本番 {p}件 / テスト {t}件"


def get_volume_bar_color(warning_state: str, *, is_recording: bool, mode: Optional[str] = None) -> str:
    """Pick progress bar color communicating normal / silent / clipping state."""
    if warning_state == "clipping":
        return ui_theme.resolve_color(ui_theme.VOL_CLIPPING, mode)
    if warning_state == "silent":
        return ui_theme.resolve_color(ui_theme.VOL_SILENT, mode)
    if is_recording:
        return ui_theme.resolve_color(ui_theme.VOL_RECORDING, mode)
    return ui_theme.resolve_color(ui_theme.VOL_IDLE, mode)


def clamp_window_position(
    x: int,
    y: int,
    win_w: int,
    win_h: int,
    screen_w: int,
    screen_h: int,
    margin: int = 8,
) -> Tuple[int, int]:
    """Clamp window top-left coordinates within primary screen bounds."""
    max_x = max(margin, int(screen_w) - int(win_w) - margin)
    max_y = max(margin, int(screen_h) - int(win_h) - margin)
    cx = min(max(int(x), margin), max_x)
    cy = min(max(int(y), margin), max_y)
    return cx, cy


class MiniGuiWindow(ctk.CTkToplevel):
    """Compact always-on-top recording controller window for MeSA."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        on_start_record: Callable[[], None],
        on_stop_record: Callable[[], None],
        on_restore: Callable[[], None],
        on_position_change: Optional[Callable[[int, int], None]] = None,
        layout: str = "vertical",
        topmost: bool = True,
        initial_pos: Optional[dict] = None,
    ) -> None:
        super().__init__(master)

        self._on_start_record = on_start_record
        self._on_stop_record = on_stop_record
        self._on_restore = on_restore
        self._on_position_change = on_position_change

        self._layout = layout if layout in VALID_LAYOUTS else "vertical"
        self._topmost = bool(topmost)
        self._initial_pos = initial_pos if isinstance(initial_pos, dict) else None
        self._pos_positioned = False
        self._last_notified_pos: Optional[Tuple[int, int]] = None
        self._closed = False

        # Cached state so layout rebuild preserves current display immediately
        self._environment = "UNCONFIGURED"
        self._prod_count = 0
        self._test_count = 0
        self._is_recording = False
        self._elapsed_text = "00:00"
        self._volume_level = 0.0
        self._warning_state = "normal"
        self._can_start = True

        # Widget refs (rebuilt when layout changes)
        self._container: Optional[ctk.CTkFrame] = None
        self._env_badge: Optional[ctk.CTkFrame] = None
        self._lbl_env: Optional[ctk.CTkLabel] = None
        self._lbl_counts: Optional[ctk.CTkLabel] = None
        self._lbl_timer: Optional[ctk.CTkLabel] = None
        self._volume_bar: Optional[ctk.CTkProgressBar] = None
        self._btn_start: Optional[ctk.CTkButton] = None
        self._btn_stop: Optional[ctk.CTkButton] = None
        self._btn_restore: Optional[ctk.CTkButton] = None

        self.title("MeSA mini")
        self.configure(fg_color=ui_theme.BG_WINDOW)
        self.resizable(False, False)
        self.attributes("-topmost", self._topmost)

        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # Closing via title-bar X returns to the main window (never exits app)
        self.protocol("WM_DELETE_WINDOW", self._handle_restore_click)

        self._build_ui()
        self._apply_geometry(use_saved_pos=True)
        self._apply_state_to_widgets()

    @property
    def layout_mode(self) -> str:
        return self._layout

    @property
    def is_topmost(self) -> bool:
        return self._topmost

    def _window_size_for_layout(self) -> Tuple[int, int]:
        return HORIZONTAL_SIZE if self._layout == "horizontal" else VERTICAL_SIZE

    def _apply_geometry(self, *, use_saved_pos: bool) -> None:
        win_w, win_h = self._window_size_for_layout()
        screen_w = max(800, int(self.winfo_screenwidth() or 1280))
        screen_h = max(600, int(self.winfo_screenheight() or 720))

        target_x: Optional[int] = None
        target_y: Optional[int] = None

        if use_saved_pos and self._initial_pos:
            raw_x = self._initial_pos.get("x")
            raw_y = self._initial_pos.get("y")
            if (
                isinstance(raw_x, int)
                and not isinstance(raw_x, bool)
                and isinstance(raw_y, int)
                and not isinstance(raw_y, bool)
            ):
                target_x, target_y = clamp_window_position(
                    raw_x, raw_y, win_w, win_h, screen_w, screen_h
                )
        elif self._pos_positioned:
            try:
                cur_x = int(self.winfo_x())
                cur_y = int(self.winfo_y())
                target_x, target_y = clamp_window_position(
                    cur_x, cur_y, win_w, win_h, screen_w, screen_h
                )
            except Exception:
                target_x, target_y = None, None

        if target_x is None or target_y is None:
            # Default: upper-right corner leaving center EMR workspace free
            target_x = max(16, screen_w - win_w - 28)
            target_y = 64

        self.geometry(f"{win_w}x{win_h}+{target_x}+{target_y}")
        self._pos_positioned = True

    def _build_ui(self) -> None:
        if self._container is not None:
            try:
                self._container.destroy()
            except Exception:
                pass

        container = ctk.CTkFrame(
            self,
            fg_color=ui_theme.BG_WINDOW,
            corner_radius=0,
        )
        container.pack(fill="both", expand=True)
        self._container = container

        if self._layout == "horizontal":
            self._build_horizontal(container)
        else:
            self._build_vertical(container)

    def _build_vertical(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=0)
        parent.grid_rowconfigure(2, weight=1)

        # Row 1: Environment badge + saved audio counts
        row1 = ctk.CTkFrame(parent, fg_color=ui_theme.BG_SURFACE, corner_radius=4, border_width=1, border_color=ui_theme.BORDER_DEFAULT)
        row1.grid(row=0, column=0, padx=8, pady=(8, 4), sticky="ew")
        self._env_badge = row1

        self._lbl_env = ctk.CTkLabel(
            row1,
            text="● 未設定",
            font=_app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_LABEL_DIM,
        )
        self._lbl_env.pack(side="left", padx=(8, 6), pady=3)

        self._lbl_counts = ctk.CTkLabel(
            row1,
            text="本番 0件 / テスト 0件",
            font=_app_font(size=11, weight="bold"),
            text_color=ui_theme.TEXT_SUBTITLE,
        )
        self._lbl_counts.pack(side="right", padx=(4, 8), pady=3)

        # Row 2: Timer + real-time volume bar
        row2 = ctk.CTkFrame(parent, fg_color="transparent")
        row2.grid(row=1, column=0, padx=8, pady=4, sticky="ew")
        row2.grid_columnconfigure(1, weight=1)

        self._lbl_timer = ctk.CTkLabel(
            row2,
            text="00:00",
            font=_app_font(size=17, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            width=58,
            anchor="w",
        )
        self._lbl_timer.grid(row=0, column=0, padx=(2, 8), sticky="w")

        self._volume_bar = ctk.CTkProgressBar(
            row2,
            height=12,
            corner_radius=5,
            fg_color=ui_theme.BG_HOVER_NEUTRAL,
            progress_color=ui_theme.VOL_IDLE,
            border_color=ui_theme.BORDER_SLATE,
            border_width=1,
        )
        self._volume_bar.grid(row=0, column=1, sticky="ew", padx=(0, 2))
        self._volume_bar.set(0.0)

        # Row 3: Start / Stop / Restore buttons
        row3 = ctk.CTkFrame(parent, fg_color="transparent")
        row3.grid(row=2, column=0, padx=8, pady=(4, 8), sticky="ew")
        row3.grid_columnconfigure(0, weight=1)
        row3.grid_columnconfigure(1, weight=1)
        row3.grid_columnconfigure(2, weight=1)

        self._btn_start = ctk.CTkButton(
            row3,
            text="● 録音",
            height=34,
            corner_radius=4,
            border_width=2,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_start_click,
        )
        self._btn_start.grid(row=0, column=0, padx=(0, 3), sticky="ew")

        self._btn_stop = ctk.CTkButton(
            row3,
            text="■ 停止",
            height=34,
            corner_radius=4,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_stop_click,
        )
        self._btn_stop.grid(row=0, column=1, padx=3, sticky="ew")

        self._btn_restore = ctk.CTkButton(
            row3,
            text="↗ 戻す",
            height=34,
            corner_radius=4,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_restore_click,
        )
        self._btn_restore.grid(row=0, column=2, padx=(3, 0), sticky="ew")

    def _build_horizontal(self, parent: ctk.CTkFrame) -> None:
        parent.grid_rowconfigure(0, weight=1)
        parent.grid_columnconfigure(3, weight=1)

        # Environment pill
        env_badge = ctk.CTkFrame(
            parent,
            fg_color=ui_theme.ENV_UNSET_BADGE_BG,
            corner_radius=4,
            border_width=1,
            border_color=ui_theme.ENV_UNSET_BADGE_BORDER,
        )
        env_badge.grid(row=0, column=0, padx=(8, 4), pady=8, sticky="ns")
        self._env_badge = env_badge

        self._lbl_env = ctk.CTkLabel(
            env_badge,
            text="● 未設定",
            font=_app_font(size=11, weight="bold"),
            text_color=ui_theme.ENV_UNSET_BADGE_TEXT,
        )
        self._lbl_env.pack(padx=7, pady=4, expand=True)

        # Counts label
        self._lbl_counts = ctk.CTkLabel(
            parent,
            text="本0/テ0",
            font=_app_font(size=11, weight="bold"),
            text_color=ui_theme.TEXT_SUBTITLE,
            width=58,
        )
        self._lbl_counts.grid(row=0, column=1, padx=3, pady=8)

        # Timer
        self._lbl_timer = ctk.CTkLabel(
            parent,
            text="00:00",
            font=_app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            width=50,
            anchor="center",
        )
        self._lbl_timer.grid(row=0, column=2, padx=2, pady=8)

        # Volume bar
        self._volume_bar = ctk.CTkProgressBar(
            parent,
            height=12,
            corner_radius=5,
            fg_color=ui_theme.BG_HOVER_NEUTRAL,
            progress_color=ui_theme.VOL_IDLE,
            border_color=ui_theme.BORDER_SLATE,
            border_width=1,
        )
        self._volume_bar.grid(row=0, column=3, padx=(4, 6), pady=8, sticky="ew")
        self._volume_bar.set(0.0)

        # Buttons
        self._btn_start = ctk.CTkButton(
            parent,
            text="● 録音",
            width=74,
            height=34,
            corner_radius=4,
            border_width=2,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_start_click,
        )
        self._btn_start.grid(row=0, column=4, padx=2, pady=8)

        self._btn_stop = ctk.CTkButton(
            parent,
            text="■ 停止",
            width=74,
            height=34,
            corner_radius=4,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_stop_click,
        )
        self._btn_stop.grid(row=0, column=5, padx=2, pady=8)

        self._btn_restore = ctk.CTkButton(
            parent,
            text="↗ 戻す",
            width=72,
            height=34,
            corner_radius=4,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._handle_restore_click,
        )
        self._btn_restore.grid(row=0, column=6, padx=(2, 8), pady=8)

    def refresh_theme(self) -> None:
        """Re-apply theme-resolved colors (for live Light/Dark/System switching)."""
        self._apply_state_to_widgets()

    def _apply_state_to_widgets(self) -> None:
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        palette = get_env_palette(self._environment)
        is_dark = ui_theme.get_effective_mode() == "dark"

        if self._env_badge is not None:
            if self._is_recording and is_dark:
                self._env_badge.configure(
                    fg_color=ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_BG),
                    border_color=ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_BORDER),
                )
            else:
                self._env_badge.configure(fg_color=palette.bg, border_color=palette.border)
        if self._lbl_env is not None:
            prefix = "● REC " if self._is_recording else "● "
            if self._is_recording:
                env_text_color = ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_TEXT)
            else:
                env_text_color = palette.text
            self._lbl_env.configure(text=f"{prefix}{palette.label}", text_color=env_text_color)

        if self._lbl_counts is not None:
            compact = self._layout == "horizontal"
            self._lbl_counts.configure(
                text=format_counts_text(
                    self._prod_count, self._test_count, compact=compact
                )
            )

        if self._lbl_timer is not None:
            timer_color = (
                ui_theme.resolve_color(ui_theme.TEXT_ERROR_DEEP)
                if self._is_recording
                else ui_theme.resolve_color(ui_theme.TEXT_PRIMARY)
            )
            self._lbl_timer.configure(text=self._elapsed_text, text_color=timer_color)

        if self._volume_bar is not None:
            raw_vol = float(self._volume_level) if math.isfinite(self._volume_level) else 0.0
            clamped = max(0.0, min(1.0, raw_vol))
            bar_color = get_volume_bar_color(
                self._warning_state, is_recording=self._is_recording
            )
            self._volume_bar.configure(progress_color=bar_color)
            self._volume_bar.set(clamped)

        if self._btn_start is not None:
            if self._is_recording or not self._can_start:
                self._btn_start.configure(
                    state="disabled",
                    fg_color=ui_theme.BG_TRACK_MUTED,
                    hover_color=ui_theme.BG_TRACK_MUTED,
                    text_color=ui_theme.TEXT_DISABLED,
                    border_color=ui_theme.BORDER_MUTED,
                    border_width=1,
                )
            else:
                self._btn_start.configure(
                    state="normal",
                    fg_color=ui_theme.REC_BTN_READY_BG,
                    hover_color=ui_theme.REC_BTN_READY_HOVER,
                    text_color=ui_theme.REC_BTN_READY_TEXT,
                    border_color=ui_theme.REC_BTN_READY_BORDER,
                    border_width=2,
                )

        if self._btn_stop is not None:
            if self._is_recording:
                self._btn_stop.configure(
                    state="normal",
                    fg_color=ui_theme.REC_BTN_READY_BG,
                    hover_color=ui_theme.REC_BTN_READY_HOVER,
                    text_color=ui_theme.REC_BTN_READY_TEXT,
                    border_color=ui_theme.REC_BTN_READY_BORDER,
                    border_width=2,
                )
            else:
                self._btn_stop.configure(
                    state="disabled",
                    fg_color=ui_theme.BG_TRACK_MUTED,
                    hover_color=ui_theme.BG_TRACK_MUTED,
                    text_color=ui_theme.TEXT_DISABLED,
                    border_color=ui_theme.BORDER_MUTED,
                    border_width=1,
                )

    def update_state(
        self,
        *,
        environment: Optional[str] = None,
        prod_count: Optional[int] = None,
        test_count: Optional[int] = None,
        is_recording: Optional[bool] = None,
        elapsed_text: Optional[str] = None,
        volume_level: Optional[float] = None,
        warning_state: Optional[str] = None,
        can_start: Optional[bool] = None,
    ) -> None:
        """Update displayed recording status without rebuilding widgets."""
        if environment is not None:
            self._environment = str(environment)
        if prod_count is not None:
            self._prod_count = max(0, int(prod_count))
        if test_count is not None:
            self._test_count = max(0, int(test_count))
        if is_recording is not None:
            self._is_recording = bool(is_recording)
        if elapsed_text is not None:
            self._elapsed_text = str(elapsed_text)
        if volume_level is not None:
            try:
                lv = float(volume_level)
                self._volume_level = lv if math.isfinite(lv) else 0.0
            except (TypeError, ValueError):
                self._volume_level = 0.0
        if warning_state is not None:
            self._warning_state = str(warning_state)
        if can_start is not None:
            self._can_start = bool(can_start)
        self._apply_state_to_widgets()

    def set_layout(self, layout: str) -> None:
        """Switch live between vertical and horizontal layout."""
        normalized = layout if layout in VALID_LAYOUTS else "vertical"
        if normalized == self._layout:
            return
        self._layout = normalized
        self._build_ui()
        self._apply_geometry(use_saved_pos=False)
        self._apply_state_to_widgets()

    def set_topmost(self, topmost: bool) -> None:
        """Toggle always-on-top window flag dynamically."""
        self._topmost = bool(topmost)
        try:
            self.attributes("-topmost", self._topmost)
        except Exception:
            pass

    def get_current_position(self) -> Optional[Tuple[int, int]]:
        try:
            return int(self.winfo_x()), int(self.winfo_y())
        except Exception:
            return None

    def _notify_position(self) -> None:
        if self._on_position_change is None:
            return
        pos = self.get_current_position()
        if pos is not None and pos != self._last_notified_pos:
            self._last_notified_pos = pos
            try:
                self._on_position_change(pos[0], pos[1])
            except Exception:
                pass

    def _handle_start_click(self) -> None:
        if self._closed:
            return
        self._on_start_record()

    def _handle_stop_click(self) -> None:
        if self._closed:
            return
        self._on_stop_record()

    def _handle_restore_click(self) -> None:
        if self._closed:
            return
        self._notify_position()
        self._on_restore()

    def close(self) -> None:
        """Persist position and destroy this miniGUI window cleanly."""
        if self._closed:
            return
        self._notify_position()
        self._closed = True
        try:
            self.destroy()
        except Exception:
            pass
