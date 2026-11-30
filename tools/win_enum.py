"""Enumerate child windows of a running process (read-only)."""
import ctypes, sys
from ctypes import wintypes

u = ctypes.windll.user32
k = ctypes.windll.kernel32
pid = int(sys.argv[1])
handles = []
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

def cb_top(hwnd, lparam):
    p = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
    if p.value == pid:
        handles.append(hwnd)
    return True
u.EnumWindows(EnumWindowsProc(cb_top), 0)

def text(hwnd):
    n = u.GetWindowTextLengthA(hwnd)
    buf = ctypes.create_string_buffer(n + 1)
    u.GetWindowTextA(hwnd, buf, n + 1)
    return buf.value.decode('gbk', errors='replace')

def cls(hwnd):
    buf = ctypes.create_string_buffer(256)
    u.GetClassNameA(hwnd, buf, 256)
    return buf.value.decode('latin1', errors='replace')

def rect(hwnd):
    r = (wintypes.RECT * 1)()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    q = r[0]
    return (q.left, q.top, q.right, q.bottom)

for top in handles:
    print(f'== TOP {top:08x} class={cls(top)} rect={rect(top)} text={text(top)!r}')
    kids = []
    EnumChildProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb_child(hwnd, lparam):
        kids.append(hwnd)
        return True
    u.EnumChildWindows(top, EnumChildProc(cb_child), 0)
    print(f'   children={len(kids)}')
    for c in kids:
        t = text(c)
        cl = cls(c)
        r = rect(c)
        print(f'   {c:08x} {cl:28s} {str(r):28s} {t!r}')
