"""Local line-only exchange for two CAD model preprocessors. No training labels."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import numpy as np

STEP = 140 / 980


def target_indices(lines, r):
    """Reidentify the exact line(s) from the frozen fourth-round manifest."""
    a,b,h = r['span']
    length = b-a
    edges = []
    for j,(x,y,u,v,_,layer) in enumerate(lines):
        if layer!=r['layer']:
            continue
        if r['vertical']:
            x,y,u,v = y,x,v,u
        if abs(u-x)<1e-6 or abs(v-y)>.004*abs(u-x):
            continue
        lo,hi = sorted((x,u))
        level = (y+v)/2
        if r['method']=='edge':
            if max(abs(lo-a),abs(hi-b),abs(level-h))<1e-6:
                return [j]
        elif (lo<=a+1e-6 and hi>=b-1e-6 and length>=.72*(hi-lo)-1e-6
              and .01349*length<=abs(level-h)<=.09251*length):
            edges.append((level,lo,hi,j))
    for low,x,u,j in edges:
        for high,y,v,k in edges:
            if low<h<high and max(abs(low+high-2*h),abs(max(x,y)-a),abs(min(u,v)-b))<1e-6:
                return [j,k]
    raise ValueError('Source probe not recovered: '+r['file'])


def clip(p,q):
    """Liang-Barsky interval on the 140-unit square."""
    a,b = 0.,1.
    for x,y in zip(p,q):
        if abs(y-x)<1e-12:
            if x<0 or x>140:
                return None
        else:
            u,v = sorted((-x/(y-x),(140-x)/(y-x)))
            a,b = max(a,u),min(b,v)
    if a>=b:
        return None
    return [[min(140.,max(0.,x+t*(y-x))) for x,y in zip(p,q)] for t in (a,b)]


def window(data, row, ids, shift):
    a,b,h = row['span']
    span = (b-a)*5.
    cx,cy = (a+b)/2+shift*span,h
    if row['vertical']:
        cx,cy = cy,cx
    scale = 140/span
    groups = defaultdict(list)
    dropped = 0
    for j,(x,y,u,v,_,layer) in enumerate(data['lines']):
        if max(x,u)<cx-span/2 or min(x,u)>cx+span/2 or max(y,v)<cy-span/2 or min(y,v)>cy+span/2:
            continue
        def xy(i,k):
            return (70+(i-cx)*scale,70-(k-cy)*scale)
        ends = clip(xy(x,y),xy(u,v))
        if ends:
            if math.dist(*ends)<STEP:
                dropped+=1
                continue
            groups[layer].append((j,ends))
    segs,layers,keys = [],[],[]
    for index,items in enumerate(groups.values(),1):
        for j,ends in items:
            segs.append(ends)
            keys.append(j)
            layers.append(index)
    return np.asarray(segs,dtype=float),layers,dict(source=keys,target=[keys.index(j) for j in ids],
        center=[cx,cy],scale=scale,omitted_short=dropped)


def encode(segs,layers):
    n = len(segs)
    lengths = np.linalg.norm(segs[:,1]-segs[:,0],axis=1)
    t = np.arange(4)[None,:,None]/3
    controls = segs[:,:1]*(1-t)+segs[:,1:]*t
    sym = dict(args=controls.reshape(n,8).tolist(),width=140,height=140,
               lengths=lengths.tolist(),layerIds=layers,commands=[0]*n,
               semanticIds=[35]*n,instanceIds=[-1]*n,rgb=[[0,0,0]]*n,
               widths=[1.]*n,boxes=[],obj_cts=[])
    counts = np.floor_divide(lengths,STEP).astype(np.int64)
    if not n or counts.min()<1 or counts.sum()>3_000_000:
        raise ValueError('Invalid point budget')
    elem = np.repeat(np.arange(n),counts)
    starts = np.cumsum(counts)-counts
    t = ((np.arange(len(elem))-starts[elem])*STEP/lengths[elem])[:,None]
    xy = segs[elem,0]*(1-t)+segs[elem,1]*t
    bounds = np.column_stack((np.minimum.reduceat(xy,starts),np.maximum.reduceat(xy,starts)))
    points = dict(coords=xy,elementIds=elem,elementlengths=lengths[elem],bboxes=bounds,
                  rgbs=np.zeros((len(elem),3),dtype=int),semanticIds=np.full(len(elem),35),
                  instanceIds=np.full(len(elem),-1))
    return sym,points


def dump(path,value):
    path.write_text(json.dumps(value,allow_nan=False,separators=(',',':')),'utf8')


def load(path):
    return json.loads(path.read_text('utf8'))


def pack(lab,output):
    probes = load(lab/'pilot4/real/index.json')
    dest = output/'exchange'
    for sub in ['sym/test','cad/test/npz_gt','cad/test/reverse_json','mapping']:
        (dest/sub).mkdir(exist_ok=True,parents=True)
    summary = []
    for drawing in sorted({r['drawing'] for r in probes}):
        data = load(output/'trace'/(drawing+'.json'))
        if data['incomplete']:
            raise ValueError('Source incomplete')
        for i,r in enumerate(probes):
            if r['drawing']!=drawing:
                continue
            if r['sha256']!=data['original_sha256']:
                raise ValueError('Invalid source digest')
            ids = target_indices(data['lines'],r)
            for tag,shift in [('a',-.18),('b',.18)]:
                stem = f'{i:04}{tag}'
                segs,layers,mapping = window(data,r,ids,shift)
                sym,points = encode(segs,layers)
                symfile = dest/'sym/test'/(stem+'_s2.json')
                npz = dest/'cad/test/npz_gt'/(stem+'.npz')
                dump(symfile,sym)
                np.savez_compressed(npz,**points)
                dump(dest/'cad/test/reverse_json'/(stem+'.json'),{
                    j:dict(type='Line',start_point=p.tolist(),end_point=q.tolist())
                    for j,(p,q) in enumerate(segs)})
                dump(dest/'mapping'/(stem+'.json'),mapping)
                # Read actual outputs back and verify both representations and identities.
                s = load(symfile)
                back = load(dest/'mapping'/(stem+'.json'))
                if [back['source'][j] for j in back['target']]!=ids:
                    raise ValueError('Unstable target')
                with np.load(npz,allow_pickle=False) as z:
                    if not all(np.array_equal(z[k],v) for k,v in points.items()):
                        raise ValueError('Dense round trip failed')
                    if not np.allclose(np.array(s['args'])[:,[0,1,6,7]],segs.reshape(-1,4)):
                        raise ValueError('Sparse round trip failed')
                summary.append(dict(window=stem,probe=r['file'],drawing=drawing,ids=ids,
                                    segments=len(segs),points=len(points['coords']),
                                    layers=max(layers),short=mapping['omitted_short']))
        print(drawing,len(summary),flush=True)
    dump(output/'exchange.json',summary)
    print('verified',len(summary),sum(x['points'] for x in summary),flush=True)


if __name__=='__main__':
    pack(*map(Path,sys.argv[1:]))