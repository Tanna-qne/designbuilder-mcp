"""Optional coverage check. Fit thresholds on local calibration sites only."""
import json
import sys
from pathlib import Path
from PIL import Image
from wall_strip_replay import read, save, buckets
from wall_strip_transfer import calibrate
from wall_strip_fusion import blend
from wall_strip_experiment import bisect_threshold,score


def profiles(im):
    # Dense horizontal runs, excluding both red arrows.
    bits = im.convert('L').point(lambda n: 1 if n < 145 else 0).crop((31,0,305,168)).tobytes()
    return [sum(bits[i:i+274])/274 for i in range(0,len(bits),274)]


def support(q,width,span):
    # A single narrow central stroke alone is insufficient. Solid ink must span
    # a central band, while double walls need sustained lines on both sides.
    band = min(q[84-width:84+width])
    left = max(q[84-span:83])
    right = max(q[85:84+span])
    flank = min(left,right)*(1-min(1,max(q[83:85])))
    return max(band,flank)


def inputs(rows,folder):
    out = []
    for r in rows:
        with Image.open(folder/r['file']) as im:
            out.append(dict(r,profile=profiles(im)))
    return out


def fill(rows,width,span):
    return [dict(r,coverage=support(r['profile'],width,span)) for r in rows]


def tune(rows):
    search = []
    for width in (3,5,7):
        for span in (36,52,68,82):
            local = fill(rows,width,span)
            one = blend(local,1.)
            t,trace = bisect_threshold(one)
            scores = buckets(one,t)
            search.append(dict(width=width,span=span,t=t,metrics=scores,rounds=len(trace)))
    def merit(r):
        q = r['metrics']
        return q['all']['correct'],min(q['clean-line']['correct'],q['furniture-solid']['correct'])
    best = max(search,key=merit)
    policy = calibrate(fill(rows,best['width'],best['span']))
    return dict(width=best['width'],span=best['span'],trials=search,**policy)


def apply_policy(rows,policy):
    return blend(fill(rows,policy['width'],policy['span']),policy['alpha'])


def main(lab,dest):
    step = read(dest/'decision.json')['step']
    cal = inputs(read(dest/f'cal-{step}.json'),lab/'clutter')
    policy = tune(cal)
    save(dest/'band-policy.json',policy)
    val = apply_policy(inputs(read(dest/'validation.json'),lab/'clutter'),policy)
    result = buckets(val,policy['t'])
    print('width, span, weight, threshold',*(policy[k] for k in ['width','span','alpha','t']))
    print('validation',result)
    save(dest/'band-scores.json',result)
    if (dest/'new-real.json').exists():
        real = apply_policy(inputs(read(dest/'new-real.json'),dest/'real'),policy)
        save(dest/'band-real.json',[dict(file=r['file'],score=r['z'],wall=int(r['z']>policy['t'])) for r in real])


if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))