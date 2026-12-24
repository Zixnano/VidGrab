"""Send a file to the Windows Recycle Bin (v15). Stdlib only."""

import os
import sys

_FO_DELETE = 3
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040            # this is what means "Recycle Bin"
_FOF_NOERRORUI = 0x0400
# Windows warns before deleting for good (network drive, bin turned off,
# file too big for the bin) instead of doing it silently.
_FOF_WANTNUKEWARNING = 0x4000

_IN_USE = (5, 32, 33, 0x78)        # access denied / sharing violations


def send_to_recycle_bin(path):
    """Recycle one file. Raises PermissionError when it is in use and OSError
    for any other failure. Off Windows (tests, source runs elsewhere) there
    is no Recycle Bin call here, so the file is removed."""
    if sys.platform != "win32":
        os.remove(path)
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p),
                    ("fFlags", wintypes.WORD), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_void_p)]

    # The list of names ends with TWO nulls (the buffer adds the second).
    names = ctypes.create_unicode_buffer(os.path.abspath(str(path)) + "\0")
    op = SHFILEOPSTRUCTW()
    op.wFunc = _FO_DELETE
    op.pFrom = ctypes.addressof(names)
    op.fFlags = (_FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT
                 | _FOF_NOERRORUI | _FOF_WANTNUKEWARNING)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code in _IN_USE:
        raise PermissionError(f"{path} is in use")
    if code or op.fAnyOperationsAborted:
        raise OSError(f"Windows could not recycle the file (code {code})")
