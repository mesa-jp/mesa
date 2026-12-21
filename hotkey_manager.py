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
import queue
import sys
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

# Windows modifier flags
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# Windows messages & PeekMessage flags
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_USER = 0x0400
WM_APP_COMMAND = 0x8001
PM_NOREMOVE = 0x0000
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
MAX_PENDING_HOTKEY_EVENTS = 256
COMMAND_TIMEOUT_SEC = 2.0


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
        """Production Win32 RegisterHotKey backend backed by a dedicated message-pump thread.

        Using a dedicated thread ensures Tkinter's own main-thread event loop cannot
        consume and discard WM_HOTKEY messages before polling runs.
        """

        def __init__(self) -> None:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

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

            self._user32.GetMessageW.argtypes = [
                ctypes.POINTER(_MSG),
                wintypes.HWND,
                wintypes.UINT,
                wintypes.UINT,
            ]
            self._user32.GetMessageW.restype = wintypes.BOOL

            self._user32.PostThreadMessageW.argtypes = [
                wintypes.DWORD,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            self._user32.PostThreadMessageW.restype = wintypes.BOOL

            self._kernel32.GetCurrentThreadId.argtypes = []
            self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD

            self._state_lock = threading.Lock()
            self._thread: Optional[threading.Thread] = None
            self._thread_id: Optional[int] = None
            self._ready_event = threading.Event()
            self._cmd_queue: "queue.Queue[tuple[str, tuple[Any, ...], threading.Event, Dict[str, Any]]]" = queue.Queue()
            self._hit_queue: "queue.Queue[int]" = queue.Queue(maxsize=MAX_PENDING_HOTKEY_EVENTS)

        @property
        def supported(self) -> bool:
            return True

        def _ensure_thread(self) -> bool:
            with self._state_lock:
                if self._thread is not None and self._thread.is_alive():
                    return self._thread_id is not None
                self._ready_event = threading.Event()
                self._thread_id = None
                ready_ev = self._ready_event
                th = threading.Thread(target=self._message_loop, args=(ready_ev,), daemon=True, name="MeSAHotkeyThread")
                self._thread = th
                th.start()
            ready_ev.wait(timeout=COMMAND_TIMEOUT_SEC)
            with self._state_lock:
                return self._thread is not None and self._thread.is_alive() and self._thread_id is not None

        def _drain_commands(self, worker_registered_ids: set[int]) -> None:
            while True:
                try:
                    kind, payload, done_ev, result_box = self._cmd_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    if kind == "register":
                        hotkey_id, modifiers, vk = payload
                        ctypes.set_last_error(0)
                        ok = bool(self._user32.RegisterHotKey(None, hotkey_id, modifiers, vk))
                        if ok:
                            worker_registered_ids.add(int(hotkey_id))
                            result_box["value"] = (True, None)
                        else:
                            err = ctypes.get_last_error()
                            result_box["value"] = (False, int(err) if err else -1)
                    elif kind == "unregister":
                        hotkey_id = payload[0]
                        ok = bool(self._user32.UnregisterHotKey(None, hotkey_id))
                        worker_registered_ids.discard(int(hotkey_id))
                        result_box["value"] = ok
                    else:
                        result_box["value"] = None
                except Exception as exc:
                    result_box["error"] = exc
                finally:
                    done_ev.set()

        def _message_loop(self, ready_ev: threading.Event) -> None:
            worker_registered_ids: set[int] = set()
            msg = _MSG()
            try:
                tid = int(self._kernel32.GetCurrentThreadId())
                # Force creation of this thread's Win32 message queue before signaling ready
                self._user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
                with self._state_lock:
                    self._thread_id = tid
                ready_ev.set()

                # Handle any command queued right before ready_ev was observed
                self._drain_commands(worker_registered_ids)

                while True:
                    ret = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if ret <= 0:
                        # 0 == WM_QUIT, -1 == GetMessageW error
                        break
                    if msg.message == WM_HOTKEY:
                        try:
                            self._hit_queue.put_nowait(int(msg.wParam))
                        except queue.Full:
                            pass
                    elif msg.message == WM_APP_COMMAND:
                        self._drain_commands(worker_registered_ids)
            finally:
                for hid in list(worker_registered_ids):
                    try:
                        self._user32.UnregisterHotKey(None, hid)
                    except Exception:
                        pass
                worker_registered_ids.clear()
                # Unblock any caller still waiting on commands queued during shutdown
                while True:
                    try:
                        _, _, done_ev, result_box = self._cmd_queue.get_nowait()
                        result_box.setdefault("error", RuntimeError("Hotkey thread stopped"))
                        done_ev.set()
                    except queue.Empty:
                        break
                with self._state_lock:
                    self._thread_id = None
                    if self._thread is threading.current_thread():
                        self._thread = None
                ready_ev.set()

        def _send_command(self, kind: str, payload: tuple[Any, ...], default: Any) -> Any:
            with self._state_lock:
                tid = self._thread_id
                th = self._thread
            if tid is None or th is None or not th.is_alive():
                return default

            done_ev = threading.Event()
            result_box: Dict[str, Any] = {}
            self._cmd_queue.put((kind, payload, done_ev, result_box))
            posted = bool(self._user32.PostThreadMessageW(tid, WM_APP_COMMAND, 0, 0))
            if not posted:
                return default
            if not done_ev.wait(timeout=COMMAND_TIMEOUT_SEC):
                return default
            if "error" in result_box:
                raise result_box["error"]
            return result_box.get("value", default)

        def register(self, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, Optional[int]]:
            if not self._ensure_thread():
                return False, -1
            res = self._send_command("register", (hotkey_id, modifiers, vk), default=(False, -1))
            if isinstance(res, tuple) and len(res) == 2:
                return bool(res[0]), res[1]
            return False, -1

        def unregister(self, hotkey_id: int) -> bool:
            with self._state_lock:
                th = self._thread
            if th is None or not th.is_alive():
                return False
            return bool(self._send_command("unregister", (hotkey_id,), default=False))

        def poll_hotkey_ids(self) -> List[int]:
            hits: List[int] = []
            while len(hits) < MAX_POLL_MESSAGES:
                try:
                    hits.append(self._hit_queue.get_nowait())
                except queue.Empty:
                    break
            return hits

        def close(self) -> None:
            with self._state_lock:
                th = self._thread
                tid = self._thread_id
            if th is None:
                return
            if tid is not None and th.is_alive():
                try:
                    self._user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
                except Exception:
                    pass
            th.join(timeout=COMMAND_TIMEOUT_SEC)
            while True:
                try:
                    self._hit_queue.get_nowait()
                except queue.Empty:
                    break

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

        def close(self) -> None:
            return None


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

        close_fn = getattr(self._backend, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
