"""Extract TMenuItem / TToolButton definitions from Delphi binary DFM in CMStudio.exe.

Usage: python pe_dfm_controls.py <exe> [dfm_resource_name]
Read-only; no messages are sent to the running program.
"""
import struct, sys, pathlib

p = pathlib.Path(sys.argv[1]); want = sys.argv[2] if len(sys.argv) > 2 else 'TFRMMAINWIN'
b = p.read_bytes()
e = struct.unpack_from('<I', b, 0x3c)[0]
optsz = struct.unpack_from('<H', b, e+20)[0]; opt = e+24
dd = opt + 96
res_rva = struct.unpack_from('<I', b, dd+16)[0]
nsec = struct.unpack_from('<H', b, e+6)[0]
secs = []
for i in range(nsec):
    o = opt+optsz+40*i
    vs, va, rs, ro = struct.unpack_from('<IIII', b, o+8)
    secs.append((va, vs, ro, rs))
def rva2off(r):
    for va, vs, ro, rs in secs:
        if va <= r < va+max(vs, rs): return ro+r-va
base = rva2off(res_rva)
def suboff(v): return base + (v & 0x7fffffff)
def children(off):
    named, idcnt = struct.unpack_from('<HH', b, off+12)
    out=[]
    for i in range(named+idcnt):
        name, sub = struct.unpack_from('<II', b, off+16+8*i)
        if name & 0x80000000:
            nr = suboff(name); ln = struct.unpack_from('<H', b, nr)[0]
            nm = b[nr+2:nr+2+2*ln].decode('utf-16le', errors='replace')
        else:
            nm = str(name & 0xffff)
        out.append((nm, sub))
    return out
def find_rdata(name):
    for typ, s1 in children(base):
        if typ not in ('10', 'RCDATA') or not (s1 & 0x80000000): continue
        for rn, s2 in children(suboff(s1)):
            if rn.upper() != name.upper() or not (s2 & 0x80000000): continue
            for lang, s3 in children(suboff(s2)):
                if s3 & 0x80000000: continue
                o = base + s3
                drva, size = struct.unpack_from('<II', b, o)
                return rva2off(drva), size
    return None, None

off, size = find_rdata(want)
if off is None:
    raise SystemExit(f'resource {want} not found')
d = b[off:off+size]
print(f'# {want}: size={size} off={off:#x}')

def ident(pos):
    n = d[pos]; pos += 1
    return d[pos:pos+n].decode('latin1'), pos+n

def read_val(pos):
    t = d[pos]; pos += 1
    if t == 0:  return None, pos
    if t == 2:  return struct.unpack_from('<b', d, pos)[0], pos+1
    if t == 3:  return struct.unpack_from('<h', d, pos)[0], pos+2
    if t == 4:  return struct.unpack_from('<i', d, pos)[0], pos+4
    if t == 5:  return '<extended>', pos+10
    if t == 6:
        n = d[pos]; pos += 1
        return d[pos:pos+n].decode('gbk', errors='replace'), pos+n
    if t == 7:
        s, pos = ident(pos); return s, pos
    if t in (8, 9): return (t == 9), pos
    if t == 10:
        n = struct.unpack_from('<I', d, pos)[0]; pos += 4
        return '<binary>', pos+n
    if t == 11:
        n = d[pos]; pos += 1
        names=[]
        for _ in range(n):
            s, pos = ident(pos); names.append(s)
        return names, pos
    if t == 12:
        n = struct.unpack_from('<I', d, pos)[0]; pos += 4
        return d[pos:pos+n].decode('gbk', errors='replace'), pos+n
    if t == 13: return None, pos
    if t == 14:
        # collection: items separated by 0x00, terminated by 0x00 (approximate)
        return '<collection>', pos
    if t == 15: return struct.unpack_from('<f', d, pos)[0], pos+4
    if t == 16: return '<currency>', pos+8
    if t == 17: return '<date>', pos+8
    if t == 18:
        n = struct.unpack_from('<I', d, pos)[0]; pos += 4
        return d[pos:pos+2*n].decode('utf-16le', errors='replace'), pos+2*n
    if t == 19: return struct.unpack_from('<q', d, pos)[0], pos+8
    if t == 20:
        n = struct.unpack_from('<I', d, pos)[0]; pos += 4
        return d[pos:pos+n].decode('utf-8', errors='replace'), pos+n
    return f'<unknown {t}>', pos

def objects(classname):
    needle = bytes([len(classname)]) + classname.encode('latin1')
    i = 0
    while True:
        i = d.find(needle, i)
        if i < 0: return
        pos = i + len(needle)
        try:
            name, pos = ident(pos)
            props = {}
            while pos < len(d) and d[pos] != 0:
                pn, pos = ident(pos)
                val, pos = read_val(pos)
                props[pn] = val
            yield name, props
        except Exception:
            pass
        i += 1

for cls in ['TMenuItem', 'TToolButton']:
    print(f'\n== {cls} ==')
    for idx, (name, props) in enumerate(objects(cls)):
        print(f'[{idx:2d}] name={name!r} caption={props.get("Caption")!r} '
              f'hint={props.get("Hint")!r} onclick={props.get("OnClick")!r} '
              f'shortcut={props.get("ShortCut")!r} enabled={props.get("Enabled")!r}')
