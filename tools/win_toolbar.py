"""Read toolbar button captions and command IDs (read-only, safe buffers).

Usage: python win_toolbar.py <toolbar_hwnd_hex>
"""
import ctypes, sys
from ctypes import wintypes

u = ctypes.windll.user32
hwnd = int(sys.argv[1], 16)

TB_GETBUTTON = 0x0417      # WM_USER + 23
TB_BUTTONCOUNT = 0x0418    # WM_USER + 24
TB_GETBUTTONTEXTW = 0x044B # WM_USER + 75

class TBBUTTON(ctypes.Structure):
    _fields_ = [
        ('iBitmap', ctypes.c_int),
        ('idCommand', ctypes.c_int),
        ('fsState', ctypes.c_ubyte),
        ('fsStyle', ctypes.c_ubyte),
        ('bReserved', ctypes.c_ubyte * 6),
        ('dwData', ctypes.c_void_p),
        ('iString', ctypes.c_void_p),
    ]

count = u.SendMessageW(hwnd, TB_BUTTONCOUNT, 0, 0)
print('buttons', count)
btn = TBBUTTON()
for i in range(count):
    ok = u.SendMessageW(hwnd, TB_GETBUTTON, i, ctypes.byref(btn))
    txt = ''
    wbuf = ctypes.create_unicode_buffer(512)
    u.SendMessageW(hwnd, TB_GETBUTTONTEXTW, btn.idCommand, ctypes.byref(wbuf))
    txt = wbuf.value
    print(f'[{i:2d}] ok={ok} cmd=0x{btn.idCommand & 0xffff:04X} '
          f'state=0x{btn.fsState:02x} style=0x{btn.fsStyle:02x} '
          f'iString={btn.iString} text={txt!r}')
