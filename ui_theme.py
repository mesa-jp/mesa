"""
MeSA (Medical SOAP Assistant) - Centralized UI Theme & Color Tokens (Step 3).

Provides:
  - Semantic `(light_hex, dark_hex)` tuples for CustomTkinter widgets.
  - `resolve_color(token, mode=None)` helper for standard `tk` / `ttk` widgets
    and dynamic single-color properties.
  - Unified `apply_appearance_mode()` + `apply_ttk_theme()` (including `clam`
    ttk style) + `apply_tk_listbox_theme()` helpers.

Zero third-party dependencies beyond already-bundled CustomTkinter / Tkinter.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Optional, Tuple, Union

import customtkinter as ctk

ColorToken = Union[str, Tuple[str, str]]

DEFAULT_JP_FONT = "Yu Gothic UI"

VALID_APPEARANCE_MODES: Tuple[str, ...] = ("system", "light", "dark")
DEFAULT_APPEARANCE_MODE: str = "system"

APPEARANCE_MODE_LABELS = {
    "system": "システムに合わせる（Windows 連動）",
    "light": "ライト",
    "dark": "ダーク",
}

_CTK_MODE_MAP = {
    "system": "System",
    "light": "Light",
    "dark": "Dark",
}


def normalize_appearance_mode(value: object, default: str = DEFAULT_APPEARANCE_MODE) -> str:
    """Normalize an appearance_mode preference string safely (Fail-Safe)."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in VALID_APPEARANCE_MODES:
            return cleaned
    return default if default in VALID_APPEARANCE_MODES else DEFAULT_APPEARANCE_MODE


def get_effective_mode(mode: Optional[str] = None) -> str:
    """Return effective concrete appearance mode: strictly 'light' or 'dark'."""
    if isinstance(mode, str):
        cleaned = mode.strip().lower()
        if cleaned in ("light", "dark"):
            return cleaned
    try:
        current = ctk.get_appearance_mode()
        if isinstance(current, str) and current.strip().lower() == "dark":
            return "dark"
    except Exception:
        pass
    return "light"


def resolve_color(token: ColorToken, mode: Optional[str] = None) -> str:
    """Resolve a semantic `(light, dark)` tuple or plain hex string to a single hex color."""
    if isinstance(token, (tuple, list)):
        if len(token) >= 2:
            eff = get_effective_mode(mode)
            return str(token[1] if eff == "dark" else token[0])
        if len(token) == 1:
            return str(token[0])
        return "#212121"
    return str(token)


# ======================================================================
# 1. Base Surfaces & Borders
# ======================================================================
BG_WINDOW: Tuple[str, str] = ("#f5f6f8", "#11161d")
BG_SURFACE: Tuple[str, str] = ("#ffffff", "#1b222c")
BG_SURFACE_SUBTLE: Tuple[str, str] = ("#fafafa", "#161c24")
BG_SURFACE_ALT: Tuple[str, str] = ("#f8f9fa", "#181f29")
BG_INPUT: Tuple[str, str] = ("#ffffff", "#0f141a")
BG_DISABLED: Tuple[str, str] = ("#f5f5f5", "#242c37")
BG_DISABLED_SUBTLE: Tuple[str, str] = ("#eeeeee", "#1e2530")
BG_HOVER_NEUTRAL: Tuple[str, str] = ("#e5e7eb", "#2c3544")
BG_HOVER_SOFT: Tuple[str, str] = ("#eceff1", "#26303d")
BG_HOVER_LIGHT: Tuple[str, str] = ("#e0e0e0", "#2f3947")
BG_NEUTRAL_BTN: Tuple[str, str] = ("#f3f4f6", "#232b37")
BG_TRACK_MUTED: Tuple[str, str] = ("#eceff1", "#26303d")
BG_HEADER_INFO_CHIP: Tuple[str, str] = ("#f0f0f0", "#1e2733")

BORDER_DEFAULT: Tuple[str, str] = ("#d1d5db", "#334155")
BORDER_SUBTLE: Tuple[str, str] = ("#e0e0e0", "#2d3748")
BORDER_MUTED: Tuple[str, str] = ("#bdbdbd", "#475569")
BORDER_SOFT: Tuple[str, str] = ("#cfd8dc", "#3b4758")
BORDER_INPUT: Tuple[str, str] = ("#9ca3af", "#475569")
BORDER_STRONG: Tuple[str, str] = ("#616161", "#526277")
BORDER_DARK_BTN: Tuple[str, str] = ("#263238", "#64748b")
BORDER_SLATE: Tuple[str, str] = ("#424242", "#64748b")
BORDER_MID_GRAY: Tuple[str, str] = ("#757575", "#526277")

# ======================================================================
# 2. Typography
# ======================================================================
TEXT_PRIMARY: Tuple[str, str] = ("#212121", "#eef2f6")
TEXT_HEADING: Tuple[str, str] = ("#1f2937", "#f1f5f9")
TEXT_BODY: Tuple[str, str] = ("#333333", "#e2e8f0")
TEXT_SUBTITLE: Tuple[str, str] = ("#374151", "#cbd5e1")
TEXT_SECONDARY: Tuple[str, str] = ("#455a64", "#cbd5e1")
TEXT_TERTIARY: Tuple[str, str] = ("#4b5563", "#94a3b8")
TEXT_LABEL_DIM: Tuple[str, str] = ("#424242", "#cbd5e1")
TEXT_MUTED: Tuple[str, str] = ("#6b7280", "#94a3b8")
TEXT_HINT: Tuple[str, str] = ("#616161", "#94a3b8")
TEXT_DISABLED: Tuple[str, str] = ("#9e9e9e", "#64748b")
TEXT_ON_ACCENT: Tuple[str, str] = ("#ffffff", "#ffffff")

# Status bar (exact light colors preserved for test compatibility)
TEXT_STATUS_NORMAL: Tuple[str, str] = ("#374151", "#cbd5e1")
TEXT_STATUS_ERROR: Tuple[str, str] = ("#c62828", "#fca5a5")
TEXT_STATUS_WARNING: Tuple[str, str] = ("#d97706", "#fcd34d")
TEXT_STATUS_SUCCESS: Tuple[str, str] = ("#1b5e20", "#6ee7b7")

# ======================================================================
# 3. Clinical Environment Banners & Badges (High-contrast anti-misread)
# ======================================================================
# Main window header banners (exact light colors preserved)
ENV_PROD_BANNER_BG: Tuple[str, str] = ("#c8e6c9", "#103824")
ENV_PROD_BANNER_BORDER: Tuple[str, str] = ("#81c784", "#34d399")
ENV_PROD_BANNER_TEXT: Tuple[str, str] = ("#1b5e20", "#a7f3d0")
ENV_PROD_BANNER_SUBTEXT: Tuple[str, str] = ("#2e7d32", "#86efac")

ENV_TEST_BANNER_BG: Tuple[str, str] = ("#ffe082", "#3d2b07")
ENV_TEST_BANNER_BORDER: Tuple[str, str] = ("#ffb300", "#fbbf24")
ENV_TEST_BANNER_TEXT: Tuple[str, str] = ("#795548", "#fde68a")
ENV_TEST_BANNER_WARN: Tuple[str, str] = ("#b71c1c", "#fca5a5")

ENV_UNSET_BANNER_BG: Tuple[str, str] = ("#eceff1", "#252c36")
ENV_UNSET_BANNER_BORDER: Tuple[str, str] = ("#b0bec5", "#64748b")
ENV_UNSET_BANNER_TEXT: Tuple[str, str] = ("#455a64", "#cbd5e1")

# miniGUI environment badges (exact light colors preserved)
ENV_PROD_BADGE_BG: Tuple[str, str] = ("#e8f5e9", "#103824")
ENV_PROD_BADGE_BORDER: Tuple[str, str] = ("#2e7d32", "#34d399")
ENV_PROD_BADGE_TEXT: Tuple[str, str] = ("#1b5e20", "#a7f3d0")
ENV_PROD_BADGE_DOT: Tuple[str, str] = ("#2e7d32", "#34d399")

ENV_TEST_BADGE_BG: Tuple[str, str] = ("#fff8e1", "#3d2b07")
ENV_TEST_BADGE_BORDER: Tuple[str, str] = ("#d97706", "#fbbf24")
ENV_TEST_BADGE_TEXT: Tuple[str, str] = ("#92400e", "#fde68a")
ENV_TEST_BADGE_DOT: Tuple[str, str] = ("#d97706", "#fbbf24")

ENV_UNSET_BADGE_BG: Tuple[str, str] = ("#eceff1", "#252c36")
ENV_UNSET_BADGE_BORDER: Tuple[str, str] = ("#757575", "#64748b")
ENV_UNSET_BADGE_TEXT: Tuple[str, str] = ("#424242", "#cbd5e1")
ENV_UNSET_BADGE_DOT: Tuple[str, str] = ("#757575", "#94a3b8")

# miniGUI active recording badge (prevents red-on-deep-green sink in dark mode)
MINIGUI_REC_BADGE_BG: Tuple[str, str] = ("#ffebee", "#45141a")
MINIGUI_REC_BADGE_BORDER: Tuple[str, str] = ("#c62828", "#f87171")
MINIGUI_REC_BADGE_TEXT: Tuple[str, str] = ("#c62828", "#fca5a5")

# ======================================================================
# 4. Recording & Action Buttons
# ======================================================================
# Main record button ready (exact light colors preserved)
REC_BTN_READY_BG: Tuple[str, str] = ("#ffebee", "#45141a")
REC_BTN_READY_HOVER: Tuple[str, str] = ("#ffcdd2", "#5c1b23")
REC_BTN_READY_TEXT: Tuple[str, str] = ("#b71c1c", "#fecaca")
REC_BTN_READY_BORDER: Tuple[str, str] = ("#c62828", "#f87171")

# Delete button text (light preserved, dark matched with record button #fecaca)
BTN_DELETE_TEXT: Tuple[str, str] = ("#c62828", "#fecaca")

# Unified disabled button style (neutral muted gray, thin border)
BTN_DISABLED_BG: Tuple[str, str] = BG_TRACK_MUTED
BTN_DISABLED_HOVER: Tuple[str, str] = BG_TRACK_MUTED
BTN_DISABLED_BORDER: Tuple[str, str] = BORDER_MUTED
BTN_DISABLED_TEXT: Tuple[str, str] = TEXT_DISABLED
BTN_DISABLED_BORDER_WIDTH: int = 1

# Main record button unavailable / check-needed warning (exact light colors preserved)
REC_BTN_UNAVAILABLE_BG: Tuple[str, str] = ("#fff3e0", "#42250a")
REC_BTN_UNAVAILABLE_HOVER: Tuple[str, str] = ("#ffe0b2", "#5a3210")
REC_BTN_UNAVAILABLE_TEXT: Tuple[str, str] = ("#e65100", "#fed7aa")
REC_BTN_UNAVAILABLE_BORDER: Tuple[str, str] = ("#ef6c00", "#fb923c")

# Primary / Secondary / Danger / Success / Soft-tinted buttons
ACCENT_PRIMARY: Tuple[str, str] = ("#1976d2", "#2563eb")
ACCENT_PRIMARY_HOVER: Tuple[str, str] = ("#1565c0", "#1d4ed8")
ACCENT_BLUE_DEEP: Tuple[str, str] = ("#1d4ed8", "#2563eb")
ACCENT_BLUE_DEEP_HOVER: Tuple[str, str] = ("#1e40af", "#1d4ed8")
ACCENT_BLUE_DARK: Tuple[str, str] = ("#1565c0", "#3b82f6")
ACCENT_BLUE_DARK_HOVER: Tuple[str, str] = ("#0d47a1", "#2563eb")

ACCENT_SUCCESS: Tuple[str, str] = ("#2e7d32", "#15803d")
ACCENT_SUCCESS_HOVER: Tuple[str, str] = ("#1b5e20", "#166534")
ACCENT_SAVE_GREEN: Tuple[str, str] = ("#388e3c", "#15803d")
ACCENT_SAVE_GREEN_HOVER: Tuple[str, str] = ("#2e7d32", "#166534")

ACCENT_DANGER: Tuple[str, str] = ("#c62828", "#dc2626")
ACCENT_DANGER_HOVER: Tuple[str, str] = ("#b71c1c", "#b91c1c")
ACCENT_DANGER_ALT: Tuple[str, str] = ("#d32f2f", "#dc2626")
ACCENT_DANGER_BORDER: Tuple[str, str] = ("#8e0000", "#ef4444")

ACCENT_WARNING: Tuple[str, str] = ("#d97706", "#d97706")
ACCENT_WARNING_HOVER: Tuple[str, str] = ("#b45309", "#b45309")
ACCENT_ORANGE: Tuple[str, str] = ("#ef6c00", "#ea580c")
ACCENT_ORANGE_HOVER: Tuple[str, str] = ("#e65100", "#c2410c")

# Primary / Success / Danger / Warning action buttons (Plan B)
# Light: preserved solid fills; Dark: deep tinted fills + bright border & crisp light text (WCAG AAA)
BTN_PRIMARY_BG: Tuple[str, str] = ("#1976d2", "#163357")
BTN_PRIMARY_HOVER: Tuple[str, str] = ("#1565c0", "#1d4372")
BTN_PRIMARY_BORDER: Tuple[str, str] = ("#0d47a1", "#60a5fa")
BTN_PRIMARY_TEXT: Tuple[str, str] = ("#ffffff", "#eff6ff")

BTN_PRIMARY_DEEP_BG: Tuple[str, str] = ("#1d4ed8", "#163357")
BTN_PRIMARY_DEEP_HOVER: Tuple[str, str] = ("#1e40af", "#1d4372")

BTN_PRIMARY_DARK_BG: Tuple[str, str] = ("#1565c0", "#163357")
BTN_PRIMARY_DARK_HOVER: Tuple[str, str] = ("#0d47a1", "#1d4372")

BTN_SUCCESS_BG: Tuple[str, str] = ("#2e7d32", "#123c26")
BTN_SUCCESS_HOVER: Tuple[str, str] = ("#1b5e20", "#195033")
BTN_SUCCESS_ACTIVE: Tuple[str, str] = ("#1b5e20", "#1b5e3a")
BTN_SUCCESS_BORDER: Tuple[str, str] = ("#1b5e20", "#34d399")
BTN_SUCCESS_TEXT: Tuple[str, str] = ("#ffffff", "#ecfdf5")

BTN_SAVE_GREEN_BG: Tuple[str, str] = ("#388e3c", "#123c26")
BTN_SAVE_GREEN_HOVER: Tuple[str, str] = ("#2e7d32", "#195033")

BTN_DANGER_BG: Tuple[str, str] = ("#c62828", "#521820")
BTN_DANGER_HOVER: Tuple[str, str] = ("#b71c1c", "#6b1f29")
BTN_DANGER_BORDER: Tuple[str, str] = ("#8e0000", "#f87171")
BTN_DANGER_TEXT: Tuple[str, str] = ("#ffffff", "#fee2e2")

BTN_WARNING_BG: Tuple[str, str] = ("#d97706", "#4a2c0a")
BTN_WARNING_HOVER: Tuple[str, str] = ("#b45309", "#633b0e")
BTN_WARNING_BORDER: Tuple[str, str] = ("#b45309", "#fbbf24")
BTN_WARNING_TEXT: Tuple[str, str] = ("#ffffff", "#fef3c7")

BTN_ORANGE_BG: Tuple[str, str] = ("#ef6c00", "#4a2508")
BTN_ORANGE_HOVER: Tuple[str, str] = ("#e65100", "#63320c")
BTN_ORANGE_BORDER: Tuple[str, str] = ("#e65100", "#fb923c")
BTN_ORANGE_TEXT: Tuple[str, str] = ("#ffffff", "#ffedd5")

# Soft-tinted outline buttons (blue / green / red / orange / teal)
TINT_BLUE_BG: Tuple[str, str] = ("#e3f2fd", "#172c47")
TINT_BLUE_HOVER: Tuple[str, str] = ("#bbdefb", "#1e3a5f")
TINT_BLUE_TEXT: Tuple[str, str] = ("#1565c0", "#93c5fd")
TINT_BLUE_BORDER: Tuple[str, str] = ("#90caf9", "#3b82f6")

TINT_BLUE_LIGHT_BG: Tuple[str, str] = ("#eff6ff", "#17253d")
TINT_BLUE_LIGHT_HOVER: Tuple[str, str] = ("#dbeafe", "#1e3a5f")
TINT_BLUE_LIGHT_TEXT: Tuple[str, str] = ("#1d4ed8", "#93c5fd")
TINT_BLUE_LIGHT_BORDER: Tuple[str, str] = ("#93c5fd", "#3b82f6")

TINT_GREEN_BG: Tuple[str, str] = ("#e8f5e9", "#133423")
TINT_GREEN_HOVER: Tuple[str, str] = ("#c8e6c9", "#1a4730")
TINT_GREEN_TEXT: Tuple[str, str] = ("#2e7d32", "#86efac")
TINT_GREEN_BORDER: Tuple[str, str] = ("#a5d6a7", "#34d399")

TINT_RED_BG: Tuple[str, str] = ("#ffffff", "#2b161b")
TINT_RED_HOVER: Tuple[str, str] = ("#ffebee", "#421d24")
TINT_RED_TEXT: Tuple[str, str] = ("#c62828", "#fca5a5")
TINT_RED_BORDER: Tuple[str, str] = ("#ef9a9a", "#f87171")

TINT_ORANGE_BG: Tuple[str, str] = ("#fff3e0", "#3a230b")
TINT_ORANGE_HOVER: Tuple[str, str] = ("#ffe0b2", "#4d2f0e")
TINT_ORANGE_TEXT: Tuple[str, str] = ("#e65100", "#fdba74")
TINT_ORANGE_BORDER: Tuple[str, str] = ("#ffb74d", "#fb923c")

TINT_TEAL_BG: Tuple[str, str] = ("#e0f2f1", "#103234")
TINT_TEAL_HOVER: Tuple[str, str] = ("#b2dfdb", "#164648")
TINT_TEAL_TEXT: Tuple[str, str] = ("#00695c", "#5eead4")
TINT_TEAL_BORDER: Tuple[str, str] = ("#4db6ac", "#2dd4bf")

# ======================================================================
# 5. Semantic Clinical Status, Volume Bar & List Colors
# ======================================================================
TEXT_ERROR: Tuple[str, str] = ("#c62828", "#fca5a5")
TEXT_ERROR_DEEP: Tuple[str, str] = ("#b71c1c", "#fca5a5")
TEXT_WARNING: Tuple[str, str] = ("#d97706", "#fcd34d")
TEXT_WARNING_DARK: Tuple[str, str] = ("#bf360c", "#fdba74")
TEXT_WARNING_AMBER: Tuple[str, str] = ("#b8860b", "#fbbf24")
TEXT_STATUS_UNVERIFIED: Tuple[str, str] = ("#f57f17", "#fbbf24")
TEXT_SUCCESS: Tuple[str, str] = ("#1b5e20", "#6ee7b7")
TEXT_SUCCESS_MID: Tuple[str, str] = ("#2e7d32", "#86efac")
TEXT_INFO: Tuple[str, str] = ("#1565c0", "#93c5fd")
TEXT_LINK: Tuple[str, str] = ("#1976d2", "#60a5fa")
STATUS_MISMATCH: Tuple[str, str] = ("#8e24aa", "#d8b4fe")

# Status indicator dots (Canvas ovals)
DOT_GREEN: Tuple[str, str] = ("#00d26a", "#34d399")
DOT_YELLOW: Tuple[str, str] = ("#fcd53f", "#fbbf24")
DOT_RED: Tuple[str, str] = ("#f8312f", "#f87171")
DOT_GRAY: Tuple[str, str] = ("#bfbfbf", "#64748b")
DOT_PURPLE: Tuple[str, str] = ("#8e24aa", "#c084fc")

# Microphone dropdown menu foregrounds (exact light colors preserved)
MIC_MENU_VERIFIED: Tuple[str, str] = ("#00a854", "#34d399")
MIC_MENU_UNVERIFIED: Tuple[str, str] = ("#b8860b", "#fbbf24")
MIC_MENU_FAILED: Tuple[str, str] = ("#f8312f", "#f87171")
MIC_MENU_DEFAULT: Tuple[str, str] = ("#757575", "#94a3b8")

# Volume bar colors (exact light colors preserved)
VOL_CLIPPING: Tuple[str, str] = ("#d32f2f", "#f87171")
VOL_SILENT: Tuple[str, str] = ("#f59e0b", "#fbbf24")
VOL_RECORDING: Tuple[str, str] = ("#2e7d32", "#34d399")
VOL_IDLE: Tuple[str, str] = ("#4caf50", "#4ade80")
VOL_MIC_TEST: Tuple[str, str] = ("#43a047", "#34d399")

# Recording & profile list foregrounds (exact light colors preserved)
LIST_PROD_VERIFIED: Tuple[str, str] = ("#1b5e20", "#6ee7b7")
LIST_TEST_VERIFIED: Tuple[str, str] = ("#1565c0", "#93c5fd")
LIST_TEST_AMBER: Tuple[str, str] = ("#b26a00", "#fbbf24")
LIST_RECOVERED: Tuple[str, str] = ("#e65100", "#fdba74")
LIST_UNSIGNED: Tuple[str, str] = ("#546e7a", "#94a3b8")
LIST_UNVERIFIABLE: Tuple[str, str] = ("#c62828", "#fca5a5")
LIST_TAMPERED: Tuple[str, str] = ("#d32f2f", "#f87171")

# Listbox selection
LISTBOX_SELECT_BG: Tuple[str, str] = ("#e3f2fd", "#1e3a5f")
LISTBOX_SELECT_FG: Tuple[str, str] = ("#0d47a1", "#e0f2fe")

# ======================================================================
# 6. SOAP Editor Highlights & Initial Credo Text
# ======================================================================
CREDO_TEXT: Tuple[str, str] = ("#546e7a", "#94a3b8")
CREDO_ACROSTIC: Tuple[str, str] = ("#263238", "#e2e8f0")

SOAP_UNCLEAR_PAREN_BG: Tuple[str, str] = ("#ffe082", "#5c3d06")
SOAP_UNCLEAR_PAREN_FG: Tuple[str, str] = ("#b71c1c", "#fde047")
SOAP_UNCLEAR_KW_BG: Tuple[str, str] = ("#fff3cd", "#3f2e0d")
SOAP_UNCLEAR_KW_FG: Tuple[str, str] = ("#bf360c", "#fdba74")
SOAP_TIMESTAMP_LINK: Tuple[str, str] = ("#0f766e", "#5eead4")
SOAP_TIMESTAMP_SEP: Tuple[str, str] = ("#cbd5e1", "#334155")

# ======================================================================
# 7. Terms Markdown Tags (terms_consent.py)
# ======================================================================
MD_H1_FG: Tuple[str, str] = ("#0f172a", "#f8fafc")
MD_H2_FG: Tuple[str, str] = ("#1e3a5f", "#93c5fd")
MD_H3_FG: Tuple[str, str] = ("#1e40af", "#bfdbfe")
MD_BODY_FG: Tuple[str, str] = ("#1f2937", "#e2e8f0")
MD_META_FG: Tuple[str, str] = ("#475569", "#94a3b8")
MD_QUOTE_BG: Tuple[str, str] = ("#f8fafc", "#16202e")
MD_QUOTE_FG: Tuple[str, str] = ("#334155", "#cbd5e1")
MD_QUOTE_WARN_BG: Tuple[str, str] = ("#fff5f5", "#3b1219")
MD_QUOTE_WARN_FG: Tuple[str, str] = ("#b71c1c", "#fecaca")
MD_TABLE_HEADER_BG: Tuple[str, str] = ("#e2e8f0", "#1e293b")
MD_TABLE_HEADER_FG: Tuple[str, str] = ("#0f172a", "#f1f5f9")
MD_TABLE_ROW_ALT_BG: Tuple[str, str] = ("#f8fafc", "#151c26")
MD_HR_FG: Tuple[str, str] = ("#cbd5e1", "#334155")
MD_CODE_FG: Tuple[str, str] = ("#1e40af", "#93c5fd")
MD_CODE_BG: Tuple[str, str] = ("#f1f5f9", "#1e293b")
MD_LINK_FG: Tuple[str, str] = ("#1565c0", "#60a5fa")

# ======================================================================
# 8. ttk Styles (clam unified theme for Treeview & Scrollbar)
# ======================================================================
TTK_TREE_BG: Tuple[str, str] = ("#ffffff", "#0f141a")
TTK_TREE_FG: Tuple[str, str] = ("#212121", "#eef2f6")
TTK_TREE_HEADING_BG: Tuple[str, str] = ("#f0f0f0", "#1e293b")
TTK_TREE_HEADING_FG: Tuple[str, str] = ("#333333", "#e2e8f0")
TTK_TREE_SEL_BG: Tuple[str, str] = ("#e3f2fd", "#1e3a5f")
TTK_TREE_SEL_FG: Tuple[str, str] = ("#0d47a1", "#e0f2fe")

TTK_TREE_DIS_BG: Tuple[str, str] = ("#f5f5f5", "#1c232d")
TTK_TREE_DIS_FG: Tuple[str, str] = ("#9e9e9e", "#64748b")
TTK_TREE_DIS_HEADING_BG: Tuple[str, str] = ("#eeeeee", "#192029")
TTK_TREE_DIS_SEL_BG: Tuple[str, str] = ("#eeeeee", "#26303d")

TTK_SCROLL_TROUGH: Tuple[str, str] = ("#f1f5f9", "#151b24")
TTK_SCROLL_THUMB: Tuple[str, str] = ("#cbd5e1", "#3b4758")
TTK_SCROLL_THUMB_ACTIVE: Tuple[str, str] = ("#94a3b8", "#526277")
TTK_SCROLL_ARROW: Tuple[str, str] = ("#475569", "#cbd5e1")


def apply_ttk_theme(mode: Optional[str] = None) -> None:
    """Configure unified ttk clam theme and styles for Treeview and Scrollbars."""
    if tk._default_root is None:
        return
    eff = get_effective_mode(mode)
    try:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(
            "DictTree.Treeview",
            font=(DEFAULT_JP_FONT, 10),
            rowheight=24,
            background=resolve_color(TTK_TREE_BG, eff),
            fieldbackground=resolve_color(TTK_TREE_BG, eff),
            foreground=resolve_color(TTK_TREE_FG, eff),
            borderwidth=0,
        )
        style.configure(
            "DictTree.Treeview.Heading",
            font=(DEFAULT_JP_FONT, 10, "bold"),
            background=resolve_color(TTK_TREE_HEADING_BG, eff),
            foreground=resolve_color(TTK_TREE_HEADING_FG, eff),
            relief="flat",
        )
        style.map(
            "DictTree.Treeview",
            background=[("selected", resolve_color(TTK_TREE_SEL_BG, eff))],
            foreground=[("selected", resolve_color(TTK_TREE_SEL_FG, eff))],
        )

        style.configure(
            "DictTreeDisabled.Treeview",
            font=(DEFAULT_JP_FONT, 10),
            rowheight=24,
            background=resolve_color(TTK_TREE_DIS_BG, eff),
            fieldbackground=resolve_color(TTK_TREE_DIS_BG, eff),
            foreground=resolve_color(TTK_TREE_DIS_FG, eff),
            borderwidth=0,
        )
        style.configure(
            "DictTreeDisabled.Treeview.Heading",
            font=(DEFAULT_JP_FONT, 10, "bold"),
            background=resolve_color(TTK_TREE_DIS_HEADING_BG, eff),
            foreground=resolve_color(TTK_TREE_DIS_FG, eff),
            relief="flat",
        )
        style.map(
            "DictTreeDisabled.Treeview",
            background=[("selected", resolve_color(TTK_TREE_DIS_SEL_BG, eff))],
            foreground=[("selected", resolve_color(TTK_TREE_DIS_FG, eff))],
        )

        style.configure(
            "Vertical.TScrollbar",
            troughcolor=resolve_color(TTK_SCROLL_TROUGH, eff),
            background=resolve_color(TTK_SCROLL_THUMB, eff),
            bordercolor=resolve_color(TTK_SCROLL_TROUGH, eff),
            arrowcolor=resolve_color(TTK_SCROLL_ARROW, eff),
            relief="flat",
        )
        style.map(
            "Vertical.TScrollbar",
            background=[("active", resolve_color(TTK_SCROLL_THUMB_ACTIVE, eff))],
        )
    except Exception:
        pass


def apply_button_state(
    button,
    enabled: bool,
    *,
    fg_color: Optional[ColorToken] = None,
    hover_color: Optional[ColorToken] = None,
    text_color: Optional[ColorToken] = None,
    border_color: Optional[ColorToken] = None,
    border_width: Optional[int] = None,
    resolve: bool = False,
    mode: Optional[str] = None,
    text: Optional[str] = None,
) -> None:
    """Switch a CTkButton between its enabled palette and the unified muted disabled style."""
    if button is None:
        return
    if enabled:
        kwargs = {"state": "normal"}
        if fg_color is not None:
            kwargs["fg_color"] = resolve_color(fg_color, mode) if resolve else fg_color
        if hover_color is not None:
            kwargs["hover_color"] = resolve_color(hover_color, mode) if resolve else hover_color
        if text_color is not None:
            kwargs["text_color"] = resolve_color(text_color, mode) if resolve else text_color
        if border_color is not None:
            kwargs["border_color"] = resolve_color(border_color, mode) if resolve else border_color
        if border_width is not None:
            kwargs["border_width"] = border_width
    else:
        kwargs = {
            "state": "disabled",
            "fg_color": resolve_color(BTN_DISABLED_BG, mode) if resolve else BTN_DISABLED_BG,
            "hover_color": resolve_color(BTN_DISABLED_HOVER, mode) if resolve else BTN_DISABLED_HOVER,
            "text_color": resolve_color(BTN_DISABLED_TEXT, mode) if resolve else BTN_DISABLED_TEXT,
            "border_color": resolve_color(BTN_DISABLED_BORDER, mode) if resolve else BTN_DISABLED_BORDER,
            "border_width": BTN_DISABLED_BORDER_WIDTH,
        }
    if text is not None:
        kwargs["text"] = text
    button.configure(**kwargs)


def apply_tk_listbox_theme(listbox, mode: Optional[str] = None) -> None:
    """Apply consistent theme colors to a standard tk.Listbox."""
    if listbox is None:
        return
    eff = get_effective_mode(mode)
    try:
        listbox.configure(
            bg=resolve_color(BG_INPUT, eff),
            fg=resolve_color(TEXT_PRIMARY, eff),
            selectbackground=resolve_color(LISTBOX_SELECT_BG, eff),
            selectforeground=resolve_color(LISTBOX_SELECT_FG, eff),
        )
    except Exception:
        pass


def apply_appearance_mode(mode: Optional[str]) -> str:
    """Apply CustomTkinter appearance mode and sync ttk styles. Returns normalized mode."""
    normalized = normalize_appearance_mode(mode)
    try:
        ctk.set_appearance_mode(_CTK_MODE_MAP[normalized])
        if normalized == "system":
            # CustomTkinter's set_appearance_mode("System") defers OS detection to a 30ms after() loop;
            # synchronize immediately so resolve_color() / ttk styles reflect the real OS theme right away.
            from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (
                AppearanceModeTracker,
            )

            AppearanceModeTracker.init_appearance_mode()
    except Exception:
        pass
    apply_ttk_theme()
    return normalized
