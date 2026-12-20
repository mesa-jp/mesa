"""
Windows Global Hotkey Manager for MeSA (Phase 2B).

Uses only Windows standard APIs via ctypes (RegisterHotKey / UnregisterHotKey /
PeekMessageW) with zero third-party keyboard-hook libraries to avoid antivirus
false positives and focus/hook instability.

IMPORTANT:
  RegisterHotKey(None, ...) binds messages to the calling thread's message queue.
  Therefore, register / poll / unregister calls MUST all happen on the main GUI
  thread (e.g. driven by Tkinter's `after()` timer).
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Protocol

# Windows modifier flags
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# Windows messages & PeekMessage flags
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001

# Virtual key codes
VK_M = 0x4D
VK_R = 0x52

# Action identifiers
ACTION_RECORD_TOGGLE = "record_toggle"
ACTION_MINIGUI_TOGGLE = "minigui_toggle"

# Common Win32 error code when another app already registered the same combo
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
MAX_POLL_MESSAGES = 64


@dataclass(frozen=True)
class HotkeySpec:
    """Definition of a single global hotkey binding."""

    action: str
    hotkey_id: int
    modifiers: int
    vk: int
    display: str
    label: str


DEFAULT_HOTKEY_SPECS: Dict[str, HotkeySpec] = {
    ACTION_RECORD_TOGGLE: HotkeySpec(
        action=ACTION_RECORD_TOGGLE,
        hotkey_id=0x4D01,
        modifiers=MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
        vk=VK_R,
        display="Ctrl+Alt+R",
        label="録音開始／終了",
    ),
    ACTION_MINIGUI_TOGGLE: HotkeySpec(
        action=ACTION_MINIGUI_TOGGLE,
        hotkey_id=0x4D02,
        modifiers=MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
        vk=VK_M,
        display="Ctrl+Alt+M",
        label="miniGUI 切替",
    ),
}


@dataclass(frozen=True)
class HotkeyRegistrationResult:
    """Status snapshot for a single hotkey action."""

    action: str
    display: str
    enabled: bool
    registered: bool
    error_code: Optional[int] = None
    message: str = ""


class HotkeyBackend(Protocol):
    """Minimal Win32 hotkey backend interface for unit testing."""

    @property
    def supported(self) -> bool: ...

    def register(self, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, Optional[int]]: ...

    def unregister(self, hotkey_id: int) -> bool: ...

    def poll_hotkey_ids(self) -> List[int]: ...


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


if sys.platform == "win32":
    from ctypes import wintypes

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", _POINT),
        ]

    class Win32HotkeyBackend:
        """Production Win32 RegisterHotKey / PeekMessageW backend."""

        def __init__(self) -> None:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._user32.RegisterHotKey.argtypes = [
                wintypes.HWND,
                ctypes.c_int,
                wintypes.UINT,
                wintypes.UINT,
            ]
            self._user32.RegisterHotKey.restype = wintypes.BOOL

            self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            self._user32.UnregisterHotKey.restype = wintypes.BOOL

            self._user32.PeekMessageW.argtypes = [
                ctypes.POINTER(_MSG),
                wintypes.HWND,
                wintypes.UINT,
                wintypes.UINT,
                wintypes.UINT,
            ]
            self._user32.PeekMessageW.restype = wintypes.BOOL

        @property
        def supported(self) -> bool:
            return True

        def register(self, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, Optional[int]]:
            ctypes.set_last_error(0)
            ok = bool(self._user32.RegisterHotKey(None, hotkey_id, modifiers, vk))
            if ok:
                return True, None
            err = ctypes.get_last_error()
            return False, int(err) if err else -1

        def unregister(self, hotkey_id: int) -> bool:
            return bool(self._user32.UnregisterHotKey(None, hotkey_id))

        def poll_hotkey_ids(self) -> List[int]:
            hits: List[int] = []
            msg = _MSG()
            # Filter strictly to WM_HOTKEY so Tkinter's own messages stay untouched.
            # Bound messages drained per tick to avoid blocking the GUI thread on anomalous floods.
            while len(hits) < MAX_POLL_MESSAGES and self._user32.PeekMessageW(
                ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE
            ):
                hits.append(int(msg.wParam))
            return hits

else:

    class Win32HotkeyBackend:  # type: ignore[no-redef]
        """No-op fallback on non-Windows platforms."""

        @property
        def supported(self) -> bool:
            return False

        def register(self, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, Optional[int]]:
            return False, None

        def unregister(self, hotkey_id: int) -> bool:
            return False

        def poll_hotkey_ids(self) -> List[int]:
            return []


def _format_failure_message(spec: HotkeySpec, error_code: Optional[int], supported: bool) -> str:
    if not supported:
        return "このOSではグローバルショートカットに対応していません。"
    if error_code == ERROR_HOTKEY_ALREADY_REGISTERED:
        return f"{spec.display} は他のアプリで使用中のため登録できませんでした。"
    if error_code is not None:
        return f"{spec.display} の登録に失敗しました（エラーコード: {error_code}）。"
    return f"{spec.display} の登録に失敗しました。"


class HotkeyManager:
    """Thread-bound manager for MeSA global hotkeys."""

    def __init__(
        self,
        specs: Optional[Dict[str, HotkeySpec]] = None,
        backend: Optional[HotkeyBackend] = None,
    ) -> None:
        self._specs: Dict[str, HotkeySpec] = dict(specs or DEFAULT_HOTKEY_SPECS)
        self._id_to_action: Dict[int, str] = {
            spec.hotkey_id: action for action, spec in self._specs.items()
        }
        self._backend: HotkeyBackend = backend if backend is not None else Win32HotkeyBackend()
        self._registered_actions: set[str] = set()
        self._last_results: Dict[str, HotkeyRegistrationResult] = {}

    @property
    def specs(self) -> Dict[str, HotkeySpec]:
        return dict(self._specs)

    @property
    def last_results(self) -> Dict[str, HotkeyRegistrationResult]:
        return dict(self._last_results)

    def apply_enabled(self, enabled_map: Dict[str, bool]) -> Dict[str, HotkeyRegistrationResult]:
        """Synchronize OS registrations to match the requested enabled state map."""
        results: Dict[str, HotkeyRegistrationResult] = {}

        for action, spec in self._specs.items():
            want_enabled = bool(enabled_map.get(action, False))
            if not want_enabled:
                if action in self._registered_actions:
                    try:
                        self._backend.unregister(spec.hotkey_id)
                    except Exception:
                        pass
                    self._registered_actions.discard(action)
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=False,
                    registered=False,
                    message="無効",
                )
                continue

            if action in self._registered_actions:
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=True,
                    registered=True,
                    message=f"{spec.display} 有効",
                )
                continue

            if not self._backend.supported:
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=True,
                    registered=False,
                    message=_format_failure_message(spec, None, supported=False),
                )
                continue

            try:
                ok, err = self._backend.register(spec.hotkey_id, spec.modifiers, spec.vk)
            except Exception as exc:
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=True,
                    registered=False,
                    error_code=-1,
                    message=f"{spec.display} の登録処理中にエラーが発生しました（{type(exc).__name__}）。",
                )
                continue
            if ok:
                self._registered_actions.add(action)
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=True,
                    registered=True,
                    message=f"{spec.display} 有効",
                )
            else:
                results[action] = HotkeyRegistrationResult(
                    action=action,
                    display=spec.display,
                    enabled=True,
                    registered=False,
                    error_code=err,
                    message=_format_failure_message(spec, err, supported=True),
                )

        self._last_results = results
        return results

    def poll(self) -> List[str]:
        """Return ordered action names triggered since the previous poll."""
        if not self._registered_actions or not self._backend.supported:
            return []
        try:
            ids = self._backend.poll_hotkey_ids()
        except Exception:
            return []
        actions: List[str] = []
        for hid in ids:
            action = self._id_to_action.get(hid)
            if action and action in self._registered_actions:
                actions.append(action)
        return actions

    def unregister_all(self) -> None:
        """Unregister every currently registered hotkey safely."""
        for action in list(self._registered_actions):
            spec = self._specs.get(action)
            if spec is not None:
                try:
                    self._backend.unregister(spec.hotkey_id)
                except Exception:
                    pass
            self._registered_actions.discard(action)

        for action, spec in self._specs.items():
            prev = self._last_results.get(action)
            enabled = prev.enabled if prev is not None else False
            self._last_results[action] = HotkeyRegistrationResult(
                action=action,
                display=spec.display,
                enabled=enabled,
                registered=False,
                message="解除済み",
            )
