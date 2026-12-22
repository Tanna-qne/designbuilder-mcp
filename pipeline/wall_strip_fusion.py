"""Frozen LoRA plus optional raster evidence, fitted on calibration sites only."""
import json
from pathlib import Path
from PIL import Image
from wall_strip_experiment import bisect_threshold,score


def evidence(im):
    # Ignore the arrows. A dimension stroke is often thin even when it spans the crop.
    pix = im.convert('L').load()
    n = len(range(36,300,3))
    cov = [sum(pix[x,y]<145 for x in range(36,300,3))/n for y in range(168)]
    # Broad solid band or flanking parallel strokes separated around the center.
    band = sum(cov[78:91])/13
    left = max(cov[35:80])
    right = max(cov[89:134])
    double = min(left,right)*(1-max(cov[83:86]))
    return max(band,double)


def augment(rows,root):
    out = []
    for r in rows:
        with Image.open(root/'clutter'/r['file']) as im:
            q = evidence(im)
        out.append(dict(r,coverage=q))
    return out


def blend(rows,alpha):
    return [dict(r,z=(1-alpha)*r['z']+alpha*(r['coverage']-.5)*2) for r in rows]


def evaluate(lab):
    folder = lab/'pilot3'
    def load(name):
        return json.loads((folder/(name+'.json')).read_text())
    step = load('decision')['chosen']
    cal = augment(load(f'cal-{step}'),lab)
    grid = {}
    for alpha in [0,.25,.5,.75,1]:
        samples = blend(cal,alpha)
        t,_ = bisect_threshold(samples)
        grid[alpha] = dict(t=t,**score(samples,t))
    chosen = max(grid,key=lambda a:grid[a]['correct'])
    val = augment(load(f'val-{step}'),lab)
    out = {}
    for alpha in grid:
        bucket = blend(val,alpha)
        parts = {'all':bucket,'original':[r for r in bucket if r['original']]}
        for r in bucket:
            parts.setdefault(r['kind']+'-'+r['style'],[]).append(r)
        out[alpha] = {k:score(v,grid[alpha]['t']) for k,v in parts.items()}
    result = dict(step=step,cal=grid,chosen=chosen,validation=out)
    (folder/'fusion.json').write_text(json.dumps(result,indent=1),'utf8')
    print('calibration',[(k,v['correct']) for k,v in grid.items()],'choice',chosen)
    print('validation',[(k,v['all']['correct']) for k,v in out.items()])
    print('chosen',out[chosen])


if __name__=='__main__':
    import sys
    evaluate(Path(sys.argv[1]))