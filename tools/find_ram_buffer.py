"""Reverse-engineering helper: locate CMStudio RAM via differential probing.

Loads two probe ASMs (0018h=9300h then 0018h=4400h) into the SAME process,
snapshots writable memory twice, and finds the byte address whose 16-bit
word changed 9300 -> 4400. That address is RAM[0x18]; RAM_BASE = addr - 0x18.

Usage:
    python find_ram_buffer.py [probe_dir]

probe_dir must contain MXJ2.IS (default: E:/计算机组成与系统原理/实验四).
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cmstudio_ctl as c
import cmstudio_mem as m

EXE = r'E:/计算机组成与系统原理/CMStudio/CMStudio.exe'
CWD = r'E:/计算机组成与系统原理/CMStudio/CMX16'
DEFAULT_PROBE_DIR = r'E:/计算机组成与系统原理/实验四'

TPL = ('#LOAD "MXJ2.IS"\n'
       '#SET RAM 0018h = %s00h\n'
       '        org   0\n'
       'start:  jmp   start\n'
       '        end\n')


def make_probe(path, value_hex):
    with open(path, 'wb') as f:
        f.write((TPL % value_hex).encode('gbk'))


def main():
    probe_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PROBE_DIR
    pa = os.path.join(probe_dir, '_findramA.ASM')
    pb = os.path.join(probe_dir, '_findramB.ASM')
    make_probe(pa, '93')
    make_probe(pb, '44')
    subprocess.run(['taskkill', '/F', '/IM', 'CMStudio.exe'],
                   capture_output=True)
    time.sleep(0.8)
    subprocess.Popen([EXE], cwd=CWD)
    time.sleep(2.2)
    h = c.find_main()
    pid = c._pid_of(h)
    ph = m.open_process(pid)
    print('pid', pid)
    try:
        c.open_file(pa, h)
        time.sleep(0.5)
        c.send('load', h)
        time.sleep(0.6)
        snap_a = m.snapshot(ph)
        c.open_file(pb, h)
        time.sleep(0.5)
        c.send('load', h)
        time.sleep(0.6)
        hits = m.diff_locate(ph, snap_a, 0x9300, 0x4400)
        print('RAM[0x18] physical address hits:', [hex(x) for x in hits])
        if hits:
            print('deduced RAM_BASE =', hex(hits[0] - 0x18))
    finally:
        for p in (pa, pb):
            if os.path.isfile(p):
                os.remove(p)
        m.k.CloseHandle(ph)


if __name__ == '__main__':
    main()
