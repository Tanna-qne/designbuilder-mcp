"""Render clutter on both classes without consulting the label mask at inference."""
from collections import defaultdict
from pathlib import Path
import json
import random
import sys

from PIL import Image, ImageDraw
from wall_strip_focus import focus_view


def clutter(view, kind, positive, seed, variant):
    """Place synthetic furniture edges or dimension strings across/near proposals."""
    if kind=='clean':
        return view.copy()
    rng = random.Random(seed)
    out = view.copy()
    draw = ImageDraw.Draw(out)
    ink = (rng.choice((16,44,80)),)*3
    sign = rng.choice((-1,1))
    y = 84 if not positive else 84-sign*rng.randint(22,39)
    width = rng.choice((2,3,4))
    x = rng.randrange(35,63)
    u = 336-rng.randrange(35,63)
    if kind=='dimension':
        draw.line((x,y,u,y),fill=ink,width=width)
        for a,s in [(x,1),(u,-1)]:
            draw.line((a,y-sign*10,a,y+sign*36),fill=ink,width=2)
            if variant:
                draw.line((a-7,y+7,a+7,y-7),fill=ink,width=3)
            else:
                draw.polygon([(a,y),(a+s*13,y-4),(a+s*13,y+4)],fill=ink)
        draw.text((168,y-sign*13),str(rng.randrange(12,80)*50),anchor='mm',fill=ink,font_size=15)
    elif kind=='furniture':
        h = rng.randint(37,60)*sign
        def rect(a,b,c,d):
            draw.rectangle((a,min(b,d),c,max(b,d)),outline=ink,width=width)
        rect(x,y,u,y+h)
        if variant:
            for a in [x+15,u-60]:
                rect(a,y+sign*6,a+45,y+h-sign*6)
            draw.line((168,y,168,y+h),fill=ink,width=width)
        else:
            for a in (x+23,147,u-58):
                rect(a,y+h-sign*11,a+35,y+h+sign*21)
    else:
        raise ValueError(kind)
    return out


def build(lab):
    data = lab/'clutter'
    data.mkdir(exist_ok=False)
    meta = json.loads((lab/'pilot2/metrics.json').read_text())
    samples = defaultdict(dict)
    for line in (lab/'focus/samples.jsonl').read_text().splitlines():
        r = json.loads(line)
        if r['split'] not in ('train','val'):
            raise ValueError('Keep test set sealed')
        samples[r['pair']][r['label']] = r
    reserved = {samples[p][0]['group'] for p in meta['training']}
    extra = {}
    for p,pair in sorted(samples.items()):
        g = pair[0]['group']
        if pair[0]['split']=='train' and g not in reserved:
            extra.setdefault(g,p)
    rows = []
    seen = set()
    for split,plans in [('fit',meta['training']),('cal',list(extra.values())[:16]),
                        ('val',meta['validation'])]:
        for i,p in enumerate(plans):
            group = samples[p][0]['group']
            if group in seen or group!=samples[p][1]['group']:
                raise ValueError('Overlapping site')
            seen.add(group)
            jobs = [('solid','clean'),('line','clean'),('solid','furniture'),('solid','dimension')]
            if split=='fit':
                jobs = [jobs[[0,2,3,1,2,3,0,2][i%8]]]
            for style,kind in jobs:
                with Image.open(lab.parent/'Swiss-Expansion'/style/(p+'.png')) as raw:
                    for y in (0,1):
                        r = samples[p][y]
                        pts = [(x+r['offset'][0],v+r['offset'][1]) for x,v in r['local_xy']]
                        view = focus_view(raw,pts)
                        view = clutter(view,kind,y,p+kind,i%2 if split!='val' else (i+1)%2)
                        name = f'{split}-{i}-{style}-{kind}-{y}.png'
                        view.save(data/name)
                        rows.append(dict(file=name,group=group,plan=p,label=y,kind=kind,
                                         style=style,split=split,original=style==('line','solid')[r['style']] and kind=='clean'))
    (data/'rows.json').write_text(json.dumps(rows,indent=1),'utf8')
    (data/'attribution.txt').write_text((lab/'focus/attribution.txt').read_text('utf8')+
        'Synthetic overlays on Swiss drawings. Furniture and dimensions are simulated.\n','utf8')
    print(len(rows),len(seen),flush=True)


if __name__=='__main__':
    build(Path(sys.argv[1]))