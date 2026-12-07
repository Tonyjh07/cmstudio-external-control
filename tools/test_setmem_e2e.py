"""End-to-end test: locate RAM_BASE by differential probe, patch a cell,
run the real task-1 program and check the final IO.

Whole flow is background-only: WM_COMMAND messages + WriteProcessMemory.
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, r'E:/计算机组成与系统原理/cmstudio-external-control/tools')
import cmstudio_ctl as c
import cmstudio_mem as m

EXE = r'E:/计算机组成与系统原理/CMStudio/CMStudio.exe'
CWD = r'E:/计算机组成与系统原理/CMStudio/CMX16'
EXP = r'E:/计算机组成与系统原理/实验四'
REAL_ASM = os.path.join(EXP, 'abc1.ASM')
PA = os.path.join(EXP, '_probeA.ASM')
PB = os.path.join(EXP, '_probeB.ASM')


def make_probe(path, value):
    src = ('#LOAD "MXJ2.IS"\n'
           '#SET RAM 0018h = %s00h\n'
           '        org   0\n'
           'start:  jmp   start\n'
           '        end\n' % value)
    with open(path, 'wb') as f:
        f.write(src.encode('gbk'))


def load_asm(h, path):
    c.open_file(path, h)
    time.sleep(0.5)
    c.send('load', h)
    time.sleep(0.6)


def main():
    make_probe(PA, '93')
    make_probe(PB, '44')
    subprocess.run(['taskkill', '/F', '/IM', 'CMStudio.exe'],
                   capture_output=True)
    time.sleep(0.8)
    subprocess.Popen([EXE], cwd=CWD)
    time.sleep(2.2)
    h = c.find_main()
    pid = c._pid_of(h)
    ph = m.open_process(pid)
    print('pid', pid)

    # step 1: snapshot with 0018h = 9300h
    load_asm(h, PA)
    snap_a = m.snapshot(ph)
    print('snapshot A regions', len(snap_a))

    # step 2: load 0018h = 4400h, diff-locate
    load_asm(h, PB)
    hits = m.diff_locate(ph, snap_a, 0x9300, 0x4400)
    print('diff hits (addr of RAM[0x18]):', [hex(x) for x in hits])
    if not hits:
        print('FAILED to locate RAM')
        return
    ram18 = hits[0]
    ram_base = ram18 - 0x18
    print('RAM_BASE =', hex(ram_base))

    # step 3: load real program, patch 0018h = 9300h, run
    load_asm(h, REAL_ASM)
    print('msgs:', [x for x in c.messages(h) if '错误' in x])
    print('before [0x18] =', hex(m.read_word(ph, ram_base, 0x18) or 0))
    ok = m.write_word(ph, ram_base, 0x18, 0x9300)
    print('write ok', ok, 'after [0x18] =', hex(m.read_word(ph, ram_base, 0x18) or 0))

    for i in range(24):
        c.send('ustep', h)
    io = c.status(h)['IO']
    ax = c.status(h)['AX']
    print('FINAL: IO =', io, ' AX =', ax, ' (expect IO=99FF, AX=99)')

    os.remove(PA)
    os.remove(PB)
    m.k.CloseHandle(ph)


if __name__ == '__main__':
    main()
