"""
Single instance locker implementation using Windows Named Mutex.
Ensures only one instance of MeSA can run at any given time.
"""

import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ERROR_ALREADY_EXISTS = 183

    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL

class SingleInstanceLocker:
    """
    Acquires an OS-level mutex. If another instance is already running,
    returns False so the second instance immediately exits.
    """
    def __init__(self, app_id=None):
        if app_id is None:
            from app_paths import get_mutex_name
            app_id = get_mutex_name()
        self.app_id = app_id
        self.mutex = None
        self.is_locked = False

    def acquire(self):
        """
        Attempts to acquire the mutex.
        Returns:
            (acquired: bool, reason: str)
            - acquired: True if this process is the first/only instance.
            - reason: "OK", "ALREADY_RUNNING", or error message.
        """
        if sys.platform != "win32":
            # Fallback for non-windows (though MeSA is windows-target)
            self.is_locked = True
            return True, "OK"

        if self.mutex is not None and self.is_locked:
            return True, "OK"

        try:
            # Create or open named mutex
            # Passing True means initial ownership is requested
            ctypes.set_last_error(0)
            self.mutex = kernel32.CreateMutexW(None, True, self.app_id)
            last_error = ctypes.get_last_error()

            if not self.mutex:
                # Failed to create/open mutex (e.g. permission error, invalid name)
                self.is_locked = False
                return False, f"Mutex creation failed (WinError: {last_error})"

            if last_error == ERROR_ALREADY_EXISTS:
                # Mutex was opened, but belongs to another process
                # Close our handle and report already running
                kernel32.CloseHandle(self.mutex)
                self.mutex = None
                self.is_locked = False
                return False, "ALREADY_RUNNING"

            self.is_locked = True
            return True, "OK"
        except Exception as e:
            if self.mutex:
                try:
                    kernel32.CloseHandle(self.mutex)
                except Exception:
                    pass
                self.mutex = None
            self.is_locked = False
            return False, f"Exception acquiring mutex: {str(e)}"

    def release(self) -> bool:
        """
        Releases the mutex and closes the handle.
        Safe to call multiple times (idempotent).
        Returns True if released successfully or already released.
        Returns False if ReleaseMutex or CloseHandle failed.
        """
        if sys.platform != "win32":
            self.is_locked = False
            self.mutex = None
            return True

        if not self.mutex:
            # Already released or never acquired; do not call Win32 APIs
            return True

        handle = self.mutex
        # Invalidate internal state immediately to prevent double close
        self.mutex = None
        self.is_locked = False

        rel_ok = bool(kernel32.ReleaseMutex(handle))

        # Attempt CloseHandle even if ReleaseMutex failed
        close_ok = bool(kernel32.CloseHandle(handle))

        if not rel_ok or not close_ok:
            return False

        return True
