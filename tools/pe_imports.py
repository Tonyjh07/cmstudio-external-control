"""Dump PE import table of an exe (no external deps)."""
import struct, sys, pathlib

p = pathlib.Path(sys.argv[1])
b = p.read_bytes()
e = struct.unpack_from('<I', b, 0x3c)[0]
assert b[e:e+4] == b'PE\0\0'
machine, nsec = struct.unpack_from('<HH', b, e+4)
optsz = struct.unpack_from('<H', b, e+20)[0]
opt = e + 24
magic = struct.unpack_from('<H', b, opt)[0]
print('machine', hex(machine), 'sections', nsec, 'magic', hex(magic))
ddoff = opt + (96 if magic == 0x10b else 112)
imports_off = struct.unpack_from('<I', b, ddoff+8)[0]
imports_size = struct.unpack_from('<I', b, ddoff+12)[0]
print('import dir', hex(imports_off), hex(imports_size))
secs = []
so = opt + optsz
for i in range(nsec):
    o = so + 40*i
    name = b[o:o+8].rstrip(b'\0').decode('latin1')
    vs, va, rs, ro = struct.unpack_from('<IIII', b, o+8)
    secs.append((name, va, vs, ro, rs))
    print(f'  {name:8s} VA={va:08x} VS={vs:08x} raw={ro:08x} size={rs:08x}')

def rva2off(rva):
    for name, va, vs, ro, rs in secs:
        if va <= rva < va + max(vs, rs):
            return ro + (rva - va)
    return None

KEY = ['Serial','Comm','Port','Socket','WSA','connect','Net','Pipe','CreateFile',
       'DeviceIoControl','WriteFile','ReadFile','SendMessage','PostMessage','FindWindow',
       'GetWindow','SetWindow','Register','Ole','Com','Co','Dde','Shell','WinExec',
       'CreateProcess','GetCommandLine','LoadLibrary','GetProcAddress','VirtualAlloc',
       'WriteProcessMemory','SetWindowsHook','CallWindowProc','Subclass','Timer']
allfuncs = []
# Delphi .idata may start with padding before the descriptor array.
# Locate descriptors by scanning 4-byte-aligned offsets whose Name field points to ASCII.
idata_off = rva2off(imports_off)
o = None
for cand in range(idata_off, idata_off + 0x300, 4):
    name_rva = struct.unpack_from('<I', b, cand+12)[0]
    q = rva2off(name_rva)
    if q is None:
        continue
    name_bytes = b[q:q+64].split(b'\0')[0]
    if name_bytes and all(32 <= c < 127 for c in name_bytes) and name_bytes.lower().endswith(b'.dll'):
        o = cand
        break
assert o is not None, 'no import descriptor found'
while o is not None:
    name_rva = struct.unpack_from('<I', b, o+12)[0]
    if name_rva == 0:
        break
    dll = b[rva2off(name_rva):].split(b'\0')[0].decode('latin1')
    oft, ts, fc, namea, fta = struct.unpack_from('<IIIII', b, o)
    tbl = rva2off(oft or fta)
    print('\nDLL', dll)
    funcs = []
    j = 0
    while tbl + 4*j + 4 <= len(b):
        v = struct.unpack_from('<I', b, tbl+4*j)[0]
        if v == 0:
            break
        if v & 0x80000000:
            nm = f'ordinal#{v & 0xffff}'
        else:
            q = rva2off(v)
            nm = b[q+2:].split(b'\0')[0].decode('latin1') if q else '?'
        funcs.append(nm)
        j += 1
    for f in funcs:
        if any(k.lower() in f.lower() for k in KEY):
            print('  *', f)
    allfuncs += funcs
    o += 20
print('\ntotal imports', len(allfuncs))
