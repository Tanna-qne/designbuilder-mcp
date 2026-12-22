"""Local transfer probes from existing CAD line caches; layer names are weak labels only."""
from collections import defaultdict,Counter
from pathlib import Path
import hashlib
import json
import math
import random
import re
import sys
from PIL import Image, ImageDraw
from wall_strip_focus import focus_view


def family(layer):
    key = layer.strip().casefold()
    if re.search(r'chair|furniture|einrichtung|stuhl|stühl|tisch|mobiliario',key):
        return 'furniture'
    if re.fullmatch(r'(?:a-anno-)?dim(?:s|ensions?|ension line)?|bemassung.*|.*massketten.*',key):
        return 'dimension'
    if re.fullmatch(r'(?:a-)?walls?|arch 0[12] (?:int|ext) wall|parede|muro|ar-paredes|ar-alv bloco|.*wände',key):
        return 'wall'
    return None


def proposals(lines):
    # Work in the coordinates of the drawing. Scale the crop by the segment length,
    # independent of the label. Only axis-aligned candidates are sampled here.
    grouped = defaultdict(list)
    for x,y,u,v,_,layer in lines:
        if family(layer) is None:
            continue
        vertical = abs(u-x)<abs(v-y)
        if vertical:
            x,y,u,v = y,x,v,u
        if abs(u-x)<1e-6 or abs(v-y)>.004*abs(u-x):
            continue
        grouped[layer,vertical].append((min(x,u),max(x,u),(y+v)/2))
    for (layer,vertical),spans in grouped.items():
        kind = family(layer)
        spans = sorted(set(spans),key=lambda t:t[2])
        for i,(a,b,h) in enumerate(spans):
            length = b-a
            for c,e,k in spans[i+1:i+150]:
                if k-h>.20*length:
                    break
                lo,hi = max(a,c),min(b,e)
                if hi-lo>=.72*max(length,e-c) and .027*(hi-lo)<=k-h<=.185*(hi-lo):
                    yield kind,layer,vertical,lo,hi,(h+k)/2,'parallel'
                    break
            if kind!='wall':
                yield kind,layer,vertical,a,b,h,'edge'


def render(lines,vertical,a,b,h):
    # All visible linework in the window is rendered identically; never color by layer.
    canvas = Image.new('L',(141,41),255)
    draw = ImageDraw.Draw(canvas)
    factor = 140/(b-a)
    for x,y,u,v,*_ in lines:
        if vertical:
            x,y,u,v = y,x,v,u
        if min(x,u)>b or max(x,u)<a or min(y,v)>h+21/factor or max(y,v)<h-21/factor:
            continue
        coords = [round(z*factor)+off for z,off in ((x-a,0),(y-h,20),(u-a,0),(v-h,20))]
        if max(map(abs,coords))<10000000:
            draw.line(coords,fill=20,width=1)
    return focus_view(canvas,[(0,20),(140,20)])


def build(lab,cad100,out):
    out.mkdir(exist_ok=False)
    meta = [json.loads(s) for s in (lab.parent.parent/'CAD-Seeds-v3/sources.jsonl').read_text('utf8').splitlines()]
    items = []
    for r in meta:
        key = r['id']
        f = lab.parent/'Mixed-CAD/cache'/(key+'.json')
        files = list(cad100.glob(key+'.*'))
        if f.exists() and len(files)==1:
            items.append((key,files[0],f,r['owner'],r['source'],r['sha256']))
    for r in json.loads((lab/'screened.json').read_text('utf8')):
        items.append((r['file'],lab/'raw'/r['file'],lab/'trace'/(r['file']+'.json'),
                      r['group'],r['source'],r['sha256']))
    samples,seen,skips = [],set(),[]
    for key,original,path,source,url,digest in items:
        if not path.exists() or hashlib.sha256(original.read_bytes()).hexdigest()!=digest:
            skips.append(key)
            continue
        lines = json.loads(path.read_text('utf8'))['lines']
        candidates = list(proposals(lines))
        rng = random.Random(key)
        rng.shuffle(candidates)
        used = Counter()
        for kind,layer,vertical,a,b,h,method in candidates:
            group = (kind,method)
            if used[group]>=(5 if kind=='wall' else 3):
                continue
            view = render(lines,vertical,a,b,h)
            identifier = hashlib.sha256(view.tobytes()).hexdigest()
            if identifier in seen:
                continue
            seen.add(identifier)
            used[group]+=1
            name = f'probe-{len(samples):04}.png'
            view.save(out/name)
            samples.append(dict(file=name,source=source,url=url,drawing=key,sha256=digest,
                                crop_hash=identifier,layer=layer,method=method,kind=kind,
                                vertical=vertical,span=[a,b,h],weak_label=int(kind=='wall')))
        if used:
            print(key,dict(used),flush=True)
    (out/'index.json').write_text(json.dumps(samples,ensure_ascii=False,indent=1),'utf8')
    print(len(samples),len({r['source'] for r in samples}),Counter(r['kind'] for r in samples),'skips',skips)


if __name__=='__main__':
    build(*map(Path,sys.argv[1:]))