"""Derive matched wall and near-miss probes from Swiss Dwellings labelled masks."""
import argparse
from pathlib import Path
import hashlib
import json
import random
from PIL import Image, ImageDraw


def candidate(mask, rng):
    # Sample strips crossing annotated wall interiors. Reject all other symbols.
    pix = mask.load()
    options = []
    for axis in (0, 1):
        def xy(h, x):
            return (x, h) if axis == 0 else (h, x)
        offsets = list(range(20, mask.width - 20, 3))
        rng.shuffle(offsets)
        for h in offsets:
            start = 0
            for end in range(mask.width + 1):
                if end < mask.width and pix[xy(h, end)] == 1:
                    continue
                if end - start >= 70:
                    a, b = start + 5, min(start + 205, end - 6)
                    # Ensure the marker lies on solid wall, not its antialiasing.
                    if all(pix[xy(h+s, t)] == 1 for s in (-1, 1) for t in range(a, b+1)):
                        for sign in rng.sample([-1, 1], 2):
                            k = h + sign * rng.randint(12, 19)
                            if all(pix[xy(k+s,t)] == 0 for s in (-1,0,1) for t in range(a, b+1)):
                                options.append((xy(h,a), xy(h,b), xy(k,a), xy(k,b)))
                                break
                start = end + 1
            if len(options) >= (12 if axis == 0 else 24):
                break
    return rng.choice(options) if options else None


def build(source, output):
    output.mkdir(parents=True, exist_ok=False)
    (output/'attribution.txt').write_text((source/'README.txt').read_text('utf8') +
        '\nAdaptation: matched positive and displaced negative strips on cropped floor plans. '
        'The red segment is a proposal, not a door or an entire wall.\n','utf8')
    seen, masks, samples = {}, set(), []
    for split in ('train', 'val', 'test'):
        for text in (source/(split+'.jsonl')).read_text('utf8').splitlines():
            row = json.loads(text)
            site = row['site']
            if seen.setdefault(site,split) != split or row['mask_hash'] in masks:
                raise ValueError('Duplicate mask or site crossing partitions')
            masks.add(row['mask_hash'])
            if split == 'test':
                continue
            rng = random.Random(row['id'])
            with Image.open(source/row['mask']) as mask:
                if hashlib.sha256(mask.tobytes()).hexdigest()!=row['mask_hash']:
                    raise ValueError('Mask hash mismatch')
                segment = candidate(mask, rng)
            if not segment:
                continue
            cx,cy = (sum(v)//4 for v in zip(*segment))
            x,y = cx-rng.randint(120,160),cy-rng.randint(120,160)
            style = rng.randrange(2)
            with Image.open(source/row['images'][style]) as raw:
                base = Image.new('RGB',(280,280),'white')
                base.paste(raw,(-x,-y))
            for label,(a,b) in enumerate((segment[2:],segment[:2])):
                view = base.copy()
                pts = [(u-x,v-y) for u,v in (a,b)]
                ImageDraw.Draw(view).line(pts,fill=(233,27,37),width=1)
                f = row['id']+'-'+str(label)+'.png'
                view.save(output/f)
                samples.append(dict(group=site,pair=row['id'],style=style,split=split,
                    local_xy=pts,offset=[x,y],image=f,label=label,mask=row['mask_hash']))
    (output/'samples.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in samples),'utf8')
    for split in ['train','val']:
        subset = [r for r in samples if r['split']==split]
        print(split,len(subset),len(set(r['group'] for r in subset)))


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source',type=Path)
    cli.add_argument('output',type=Path)
    opts = cli.parse_args()
    build(opts.source,opts.output)