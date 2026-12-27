"""Cross-process local stop signal.

Windows: a manual-reset named event (Local\\IdleCafeGrid.Stop.<name>).
Other platforms: a file in the temp directory, for development only.
"""

import sys
import tempfile
from pathlib import Path

from client.clock import mono

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateEventW.restype = wintypes.HANDLE
    _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.SetEvent.restype = wintypes.BOOL
    _kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.ResetEvent.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _WAIT_OBJECT_0 = 0
    _PREFIX = "Local\\IdleCafeGrid.Stop."


class StopSignal:
    def __init__(self, name: str) -> None:
        if not name or any(ch.isspace() for ch in name):
            raise ValueError("signal name must be non-empty and contain no whitespace")
        self.name = name
        if sys.platform == "win32":
            self._event_name = _PREFIX + name
            handle = _kernel32.CreateEventW(None, True, False, self._event_name)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = handle
            self._path = None
        else:
            self._handle = None
            self._path = Path(tempfile.gettempdir()) / f"idlecafe-stop-{name}"

    def set(self) -> None:
        if self._handle is not None:
            if not _kernel32.SetEvent(self._handle):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            assert self._path is not None
            self._path.write_text(str(mono()), encoding="utf-8")

    def is_set(self) -> bool:
        if self._handle is not None:
            return _kernel32.WaitForSingleObject(self._handle, 0) == _WAIT_OBJECT_0
        assert self._path is not None
        return self._path.exists()

    def reset(self) -> None:
        if self._handle is not None:
            if not _kernel32.ResetEvent(self._handle):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            assert self._path is not None
            self._path.unlink(missing_ok=True)

    def close(self) -> None:
        if self._handle is not None:
            _kernel32.CloseHandle(self._handle)
            self._handle = None
        # Closing a sender must not clear a pending stop. The trial owner resets it.

    def __enter__(self) -> "StopSignal":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
