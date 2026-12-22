"""Measure an input-only pixel baseline on the same paired wall task."""
from pathlib import Path
import json
from PIL import Image


def features(im):
    # Probe center darkness and boundary support on either side of it.
    pixels = im.convert('L').load()
    runs = [sum(pixels[x,y]<150 for x in range(32,304,3))/91 for y in range(168)]
    return [runs[84]]+[max(runs[84],min(max(runs[84-k:84]),max(runs[85:85+k]))) for k in (8,16,24,32,48)]


def main(d):
    src = d/'focus'
    meta = json.loads((d/'pilot1/metrics.json').read_text())
    rows = [json.loads(line) for line in (src/'samples.jsonl').read_text().splitlines()]
    by_set = {'train':[], 'val':[], 'unused':[]}
    for r in rows:
        with Image.open(src/r['image']) as im:
            r['coverage'] = features(im)
        k = 'train' if r['split']=='train' else 'val' if r['pair'] in meta['validation'] else 'unused'
        by_set[k].append(r)
    def hits(group,j,t):
        return sum((r['coverage'][j]>=t)==r['label'] for r in group)
    train = by_set['train']
    _,j,t = max((hits(train,j,t),j,t) for j in range(6) for t in [.5,.6,.7,.8,.9,.95])
    results = {}
    for k,g in by_set.items():
        results[k] = dict(hits=hits(g,j,t),count=len(g),sites=len({r['group'] for r in g}))
    report = dict(feature=j,threshold=t,scores=results)
    print(report)
    (d/'pixel.json').write_text(json.dumps(report),'utf8')


if __name__=='__main__':
    import sys
    main(Path(sys.argv[1]))