"""Conservative text recovery for paired local T3 exports. Never edit either DWG."""
from collections import defaultdict
import json
from math import floor, hypot, isfinite
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile


def original_path(path):
    """Only an exact sibling can supply missing text. No directory search."""
    if path.suffix.lower() not in ('.dwg','.dxf') or not path.stem.lower().endswith('_t3'):
        return None
    if len(path.stem) <= 3:
        return None
    other = path.with_name(path.stem[:-3] + '.dwg')
    return other if other.is_file() and not other.is_symlink() else None


def decode_text(bits):
    # Observed TCH_TEXT variant. Its short string and two full doubles start
    # at different bit offsets. Decline unknown layouts instead of guessing.
    if not isinstance(bits, str) or '17C0009' not in bits:
        return None
    part = bits.split('17C0009',1)[1]
    try:
        length = int(part[:2],16)
        if not 3 <= length <= 71 or part[2*length:2*length+2] != '00':
            return None
        word = bytes.fromhex(part[2:2*length]).decode('gbk')
        if not re.fullmatch(r'[\u3400-\u9fff0-9A-Za-z ]{1,35}',word):
            return None
        buf = bytes.fromhex(part[2*length+2:2*length+36])
        if len(buf)!=17 or buf[0]>>6 or buf[8]&0x30:
            return None
        def number(start, offset):
            chunk = int.from_bytes(buf[start:start+9],'big') << offset
            return struct.unpack('<d',chunk.to_bytes(10,'big')[1:9])[0]
        x,y = number(0,2),number(8,4)
        if all(isfinite(v) for v in (x,y)):
            return word.replace(' ',''),x,y
    except (ValueError, OverflowError):
        pass
    return None


def candidates(payload):
    types = {c['number'] for c in payload['CLASSES'] if c.get('dxfname')=='TCH_TEXT'}
    layers = {e['handle'][-1]:e['name'] for e in payload['OBJECTS']
              if e.get('object')=='LAYER' and e.get('handle') and e.get('name')}
    for obj in payload['OBJECTS']:
        if obj.get('type') not in types or obj.get('entmode')!=2 or not obj.get('layer'):
            continue
        layer = layers.get(obj['layer'][-1])
        decoded = decode_text(obj.get('unknown_bits'))
        if decoded and layer:
            yield (*decoded,layer)


def match(labels, source, allowed, tolerance=.01):
    """Unique in both directions with the same layer, length and insertion point."""
    index = defaultdict(list)
    for i,(s,x,y,_,layer) in enumerate(labels):
        if s and set(s)=={'?'} and isfinite(x) and isfinite(y):
            index[layer.casefold(),floor(x/tolerance),floor(y/tolerance)].append(i)
    proposals = defaultdict(list)
    for name,x,y,layer in source:
        if not allowed.fullmatch(name):
            continue
        ix,iy = floor(x/tolerance),floor(y/tolerance)
        near = [i for u in range(ix-1,ix+2) for v in range(iy-1,iy+2)
                for i in index.get((layer.casefold(),u,v),())
                if len(labels[i][0])==len(name) and hypot(labels[i][1]-x,labels[i][2]-y)<tolerance]
        if len(near)==1:
            proposals[near[0]].append(name)
    return {i:names[0] for i,names in proposals.items() if len(names)==1}


def recover(labels, original, allowed, scale):
    raw = os.environ.get('DBMCP_DWG2DXF','')
    exe = Path(raw).with_name('dwgread.exe') if raw and Path(raw).is_absolute() else None
    if not exe or not exe.is_file():
        return dict(status='reader_unavailable',restored=0)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/'original.json'
            subprocess.run([exe,'-O','JSON','-o',target,original.resolve()],cwd=tmp,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           check=True,timeout=100,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if target.stat().st_size > 256*1024**2:
                return dict(status='size_limit',restored=0)
            payload = json.loads(target.read_bytes())
        updates = match(labels,candidates(payload),allowed,min(.01,.00001/scale))
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        return dict(status='reader_failed',restored=0)
    if len({tuple(labels[i][1:3]) for i in updates})<3:
        return dict(status='insufficient_matches',restored=0)
    for i,name in updates.items():
        labels[i] = (name,*labels[i][1:])
    return dict(status='matched',restored=len(updates),source=original.name)
