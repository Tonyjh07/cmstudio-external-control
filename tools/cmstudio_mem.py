"""Locate and write CMStudio model-machine RAM entirely in the background.

CMStudio (32-bit Delphi process) keeps the model RAM as a heap byte array:
  - logical address N maps to RAM_BASE + N (little-endian 16-bit word)
  - RAM_BASE is a heap address that CHANGES every process start
  - the block starts with mostly zeros and has malloc metadata nearby

Reliable location strategy (differential probe):
  1. load ASM-A with #SET RAM 0018h = 9300h  -> snapshot
  2. load ASM-B with #SET RAM 0018h = 4400h  -> snapshot
  3. the unique byte that changed 93 -> 44 at the SAME address is RAM[0x18]
     RAM_BASE = that_address - 0x18
This needs no focus, no mouse, no keyboard.

Once RAM_BASE is known for the current process, write_word() patches any
cell directly via WriteProcessMemory (PROCESS_ALL_ACCESS).
"""
import ctypes
import struct
from ctypes import wintypes

k = ctypes.windll.kernel32
k.OpenProcess.restype = ctypes.c_void_p
k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k.VirtualQueryEx.restype = ctypes.c_size_t
k.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_size_t]
k.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
k.WriteProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
k.CloseHandle.argtypes = [ctypes.c_void_p]

ALL_ACCESS = 0x1F0FFF


class MBI(ctypes.Structure):
    _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                ('AllocationProtect', wintypes.DWORD), ('RegionSize', ctypes.c_size_t),
                ('State', wintypes.DWORD), ('Protect', wintypes.DWORD),
                ('Type', wintypes.DWORD)]


def open_process(pid):
    return k.OpenProcess(ALL_ACCESS, False, pid)


def read_mem(ph, addr, size):
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t()
    if not k.ReadProcessMemory(ph, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
        return None
    return buf.raw[:got.value]


def write_mem(ph, addr, data):
    buf = ctypes.create_string_buffer(data)
    return bool(k.WriteProcessMemory(ph, ctypes.c_void_p(addr), buf,
                                     len(data), None))


def regions(ph, writable=True):
    out = []
    addr = 0
    mi = MBI()
    while addr < 0x7FFFFFFF:
        if not k.VirtualQueryEx(ph, ctypes.c_void_p(addr), ctypes.byref(mi),
                                ctypes.sizeof(mi)):
            break
        base = int(mi.BaseAddress or 0)
        size = mi.RegionSize
        if size == 0 or addr >= base + size:
            break
        if mi.State == 0x1000 and (mi.Protect == 0x04 if writable
                                    else mi.Protect in (0x02, 0x04, 0x08)):
            out.append((base, size))
        addr = base + size
    return out


def snapshot(ph):
    snap = {}
    for base, size in regions(ph, writable=True):
        if size > 0x1000000:
            continue
        data = read_mem(ph, base, size)
        if data:
            snap[base] = data
    return snap


def locate_ram_base_by_probe(ph):
    """Find RAM_BASE by scanning for a 16-bit word value 0x9300 in a
    RAM-like zero block. Caller should have loaded ASM with 0018h=9300h.
    Returns list of candidate RAM_BASE addresses.
    """
    cands = []
    for base, size in regions(ph, writable=True):
        if size < 0x1000:
            continue
        data = read_mem(ph, base, min(size, 0x10000))
        if not data:
            continue
        for off in range(0x18, min(len(data) - 2, 0x400)):
            if data[off] == 0x93 and data[off + 1] == 0x00:
                # check RAM-header context: zeros in [off-0x18, off)
                lo = max(0, off - 0x18)
                zc = sum(1 for x in data[lo:off] if x == 0)
                if zc >= 0x18:
                    cands.append(base + off - 0x18)
    return cands


def diff_locate(ph, snap_a, val_a=0x9300, val_b=0x4400):
    """Given snapshot A (with 0018h=val_a) and current memory (val_b),
    find the unique address whose 16-bit word changed val_a -> val_b.
    """
    snap_b = snapshot(ph)
    lo_a = val_a & 0xFF
    hi_a = val_a >> 8
    lo_b = val_b & 0xFF
    hi_b = val_b >> 8
    hits_le = []
    for base, data_a in snap_a.items():
        data_b = snap_b.get(base)
        if data_b is None:
            continue
        n = min(len(data_a), len(data_b)) - 1
        for i in range(n):
            if (data_a[i] == lo_a and data_a[i + 1] == hi_a and
                    data_b[i] == lo_b and data_b[i + 1] == hi_b):
                hits_le.append(base + i)
    return hits_le


# ---- high-level API: differential probe location -------------------------

class RamMap:
    """Holds the physical address of a known RAM cell (the anchor).

    The model RAM maps logical address N to physical (cell_addr_18 + N - 0x18),
    where cell_addr_18 is the physical byte address of logical cell 0x18.
    """

    def __init__(self, cell_addr_of_18):
        self.cell_18 = cell_addr_of_18

    def phys(self, logical_addr):
        return self.cell_18 + logical_addr - 0x18

    def read(self, ph, logical_addr):
        raw = read_mem(ph, self.phys(logical_addr), 2)
        return int.from_bytes(raw, 'little') if raw else None

    def write(self, ph, logical_addr, value):
        return write_mem(ph, self.phys(logical_addr),
                         int(value & 0xFFFF).to_bytes(2, 'little'))

    def to_dict(self):
        return {'cell_addr_18': hex(self.cell_18)}


def locate_via_probe(ctl, ph, exp_dir, val_a=0x9300, val_b=0x4400):
    """Locate RAM by loading two probe ASMs and diffing process memory.

    ctl: the cmstudio_ctl module (provides open_file, send, find_main).
    Returns a RamMap, or None. NOTE: leaves CMStudio showing probe B;
    caller must load the real program afterwards.
    """
    import os
    import time
    pa = os.path.join(exp_dir, '_cm_probeA.ASM')
    pb = os.path.join(exp_dir, '_cm_probeB.ASM')
    tpl = ('#LOAD "MXJ2.IS"\n'
           '#SET RAM 0018h = %s00h\n'
           '        org   0\n'
           'start:  jmp   start\n'
           '        end\n')
    with open(pa, 'wb') as f:
        f.write((tpl % ('%02X' % (val_a >> 8))).encode('gbk'))
    with open(pb, 'wb') as f:
        f.write((tpl % ('%02X' % (val_b >> 8))).encode('gbk'))
    h = ctl.find_main()
    try:
        ctl.open_file(pa, h)
        time.sleep(0.5)
        ctl.send('load', h)
        time.sleep(0.6)
        snap_a = snapshot(ph)
        ctl.open_file(pb, h)
        time.sleep(0.5)
        ctl.send('load', h)
        time.sleep(0.6)
        hits = diff_locate(ph, snap_a, val_a, val_b)
    finally:
        for p in (pa, pb):
            if os.path.isfile(p):
                os.remove(p)
    if not hits:
        return None
    return RamMap(hits[0])


def read_word(ph, ram_base, addr):
    raw = read_mem(ph, ram_base + addr, 2)
    return int.from_bytes(raw, 'little') if raw else None


def write_word(ph, ram_base, addr, value):
    return write_mem(ph, ram_base + addr, int(value & 0xFFFF).to_bytes(2, 'little'))


if __name__ == '__main__':
    import sys
    sys.path.insert(0, r'E:/计算机组成与系统原理/cmstudio-external-control/tools')
    import cmstudio_ctl as c
    h = c.find_main()
    pid = c._pid_of(h)
    ph = open_process(pid)
    print('pid', pid)
    for base in locate_ram_base_by_probe(ph):
        print('candidate RAM_BASE=%#x  [0x18]=%s [0x260]=%s' %
              (base, hex(read_word(ph, base, 0x18) or 0),
               hex(read_word(ph, base, 0x260) or 0)))
    k.CloseHandle(ph)
