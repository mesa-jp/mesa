"""
MeSA (Medical SOAP Assistant) - Windows IME Composition Font Helper
Python 3.14 / 完全寛容型ライセンス版 (非LGPL)

Windows環境において、日本語IME未確定文字列（インライン変換中の文字）の描画フォントを
ウィジェットのフォント（Yu Gothic UI 等）と一致させるための軽量ヘルパー。
ctypes を用いて imm32.dll (ImmSetCompositionFontW) を呼び出します（新規外部ライブラリ不要）。
"""

import sys
import re

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes as wt

    class LOGFONTW(ctypes.Structure):
        _fields_ = [
            ("lfHeight", wt.LONG),
            ("lfWidth", wt.LONG),
            ("lfEscapement", wt.LONG),
            ("lfOrientation", wt.LONG),
            ("lfWeight", wt.LONG),
            ("lfItalic", wt.BYTE),
            ("lfUnderline", wt.BYTE),
            ("lfStrikeOut", wt.BYTE),
            ("lfCharSet", wt.BYTE),
            ("lfOutPrecision", wt.BYTE),
            ("lfClipPrecision", wt.BYTE),
            ("lfQuality", wt.BYTE),
            ("lfPitchAndFamily", wt.BYTE),
            ("lfFaceName", wt.WCHAR * 32),
        ]

    imm32 = ctypes.WinDLL("imm32", use_last_error=True)

    imm32.ImmGetContext.argtypes = [wt.HWND]
    imm32.ImmGetContext.restype = wt.HANDLE

    imm32.ImmSetCompositionFontW.argtypes = [wt.HANDLE, ctypes.POINTER(LOGFONTW)]
    imm32.ImmSetCompositionFontW.restype = wt.BOOL

    imm32.ImmReleaseContext.argtypes = [wt.HWND, wt.HANDLE]
    imm32.ImmReleaseContext.restype = wt.BOOL


def setup_ime_font(
    widget,
    font_name: str = None,
    font_size_px: int = None,
    font_size_pt: int = None,
):
    """
    指定したウィジェット (CTkTextbox, CTkEntry, tk.Text, tk.Entry) に
    フォーカス取得時 (<FocusIn>) の IME 未確定文字列フォント設定をバインド。

    【案A: 自動検出モード】
    font_name や font_size_px が未指定（None）の場合、対象ウィジェットから直接
    フォントファミリ（例: "Yu Gothic UI"）およびピクセルサイズ（例: 13, 12）を
    自動検知し、確定後テキストと1ピクセルも狂わずに完全一致させます。
    """
    if sys.platform != "win32":
        return

    try:
        def _apply_ime_font(event=None):
            try:
                target = getattr(widget, "_textbox", getattr(widget, "_entry", widget))
                hwnd = target.winfo_id()
                if not hwnd:
                    return

                # 1. フォントファミリ名とピクセルサイズの決定（自動検知 or 明示指定）
                actual_name = font_name
                actual_size = font_size_px if font_size_px is not None else font_size_pt

                # ウィジェットの CTkFont から自動検知
                if actual_name is None or actual_size is None:
                    try:
                        ctk_font = widget.cget("font")
                        if hasattr(ctk_font, "_family") and actual_name is None:
                            actual_name = str(ctk_font._family).strip()
                        if hasattr(ctk_font, "_size") and actual_size is None:
                            actual_size = abs(int(ctk_font._size))
                    except Exception:
                        pass

                # Tkinter 内部ウィジェットの設定文字列から自動検知（フォールバック）
                if actual_name is None or actual_size is None:
                    try:
                        raw_font = str(target.cget("font"))
                        if actual_size is None:
                            m_size = re.search(r"(-?\d+)", raw_font)
                            if m_size:
                                actual_size = abs(int(m_size.group(1)))
                        if actual_name is None:
                            m_name = re.search(r"\{?([^0-9\-{}]+)\}?", raw_font)
                            if m_name:
                                actual_name = m_name.group(1).strip()
                    except Exception:
                        pass

                # 安全デフォルト
                if not actual_name:
                    actual_name = "Yu Gothic UI"
                if not actual_size:
                    actual_size = 13

                himc = imm32.ImmGetContext(hwnd)
                if himc:
                    try:
                        lf = LOGFONTW()
                        # Windows GDI LOGFONTW:
                        # 負値のピクセル高さを渡すことで、文字の em-height (文字実寸高さ) と完全一致
                        lf.lfHeight = -abs(int(actual_size))
                        lf.lfFaceName = actual_name
                        lf.lfCharSet = 128  # SHIFTJIS_CHARSET (日本語文字セット)
                        set_ok = bool(imm32.ImmSetCompositionFontW(himc, ctypes.byref(lf)))
                    finally:
                        rel_ok = bool(imm32.ImmReleaseContext(hwnd, himc))
            except Exception:
                pass

        target = getattr(widget, "_textbox", getattr(widget, "_entry", widget))
        target.bind("<FocusIn>", _apply_ime_font, add="+")
    except Exception:
        pass
