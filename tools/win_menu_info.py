"""Read menu captions via MENUITEMINFO (safe read-only)."""
import ctypes, sys
from ctypes import wintypes
u = ctypes.windll.user32

class MENUITEMINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.UINT), ('fMask', wintypes.UINT),
                ('fType', wintypes.UINT), ('fState', wintypes.UINT),
                ('wID', wintypes.UINT), ('hSubMenu', wintypes.HMENU),
                ('hbmpChecked', wintypes.HBITMAP), ('hbmpUnchecked', wintypes.HBITMAP),
                ('dwItemData', ctypes.c_void_p), ('dwTypeData', wintypes.LPWSTR),
                ('cch', wintypes.UINT), ('hbmpItem', wintypes.HBITMAP)]

MIIM_ID = 0x0002
MIIM_SUBMENU = 0x0004
MIIM_STRING = 0x0040
MIIM_TYPE = 0x0010
MIIM_FTYPE = 0x0100
MIIM_STATE = 0x0001

def read(hmenu, pos):
    mi = MENUITEMINFO()
    mi.cbSize = ctypes.sizeof(MENUITEMINFO)
    mi.fMask = MIIM_ID | MIIM_SUBMENU | MIIM_STRING | MIIM_STATE
    buf = ctypes.create_unicode_buffer(256)
    mi.dwTypeData = ctypes.cast(buf, wintypes.LPWSTR)
    mi.cch = 256
    ok = u.GetMenuItemInfoW(hmenu, pos, True, ctypes.byref(mi))
    if not ok:
        return None
    return mi, buf.value

def walk(hmenu, prefix=''):
    cnt = u.GetMenuItemCount(hmenu)
    for i in range(cnt):
        r = read(hmenu, i)
        if r is None:
            continue
        mi, txt = r
        flag = ''
        if mi.fState & 0x0008: flag += ' DISABLED'
        if mi.fState & 0x0001: flag += ' CHECKED'
        print(f'{prefix}[{i}] id=0x{mi.wID & 0xffff:04X}{flag} sub={bool(mi.hSubMenu)} {txt!r}')
        if mi.hSubMenu:
            walk(mi.hSubMenu, prefix + '  ')

hwnd = int(sys.argv[1], 16)
walk(u.GetMenu(hwnd))
