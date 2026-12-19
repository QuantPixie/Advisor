"""Start local Advisor using its own interpreter and installed components."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def windows_job() -> None:
    """On Windows, keep the service and its descendants in a job tied to the service lifetime."""
    if os.name != "nt":
        return

    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("working_set_min", ctypes.c_size_t),
            ("working_set_max", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io", ctypes.c_ulonglong * 6),
            ("memory", ctypes.c_size_t * 4),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not (
        kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    ):
        error = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(error)
    # Keep the non-inheritable handle until process exit. Windows closes it even after a forced exit.


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "site-packages"))
    if codex := os.environ.get("ADVISOR_DESKTOP_CODEX"):
        sys.path.insert(1, codex)
    from advisor.__main__ import desktop_main
    from advisor.config import WEB_DIR

    if sys.argv[1:] == ["--verify"]:
        if not (WEB_DIR / "index.html").is_file():
            raise SystemExit("The bundled Advisor wheel is missing the dashboard")
        return
    windows_job()
    desktop_main()


if __name__ == "__main__":
    main()
