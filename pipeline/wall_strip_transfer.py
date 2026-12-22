"""Compare two frozen LoRAs on CAD crops, with calibration only on Swiss data."""
from collections import Counter
from pathlib import Path
from PIL import Image
from wall_strip_fusion import augment,blend,evidence
from wall_strip_replay import read,save,buckets
from wall_strip_experiment import bisect_threshold,score


def calibrate(rows):
    # Only the threshold search is monotone. Refine intervals for alpha
    # empirically, keeping all previous points because performance can fluctuate.
    grid = {}
    points = [0.,.5,1.]
    for level in range(4):
        for a in points:
            if a in grid:
                continue
            part = blend(rows,a)
            t,trace = bisect_threshold(part)
            groups = buckets(part,t)
            grid[a] = dict(t=t,groups=groups,trace=trace,level=level)
        def merit(a):
            g = grid[a]['groups']
            return (g['all']['correct'],min(g['clean-line']['correct'],g['furniture-solid']['correct']),-a)
        best = max(grid,key=merit)
        delta = .25/(2**level)
        points = [max(0.,best-delta),min(1.,best+delta)]
    return dict(alpha=best,t=grid[best]['t'],grid=grid)


def label_audit(rows):
    out = {}
    for key in ['wall','furniture','dimension','all','parallel','edge']:
        items = [r for r in rows if key=='all' or key in (r['kind'],r['method'])]
        out[key] = dict(n=len(items),sources=len({r['source'] for r in items}),
                        raw=sum((r['z']>0)==r['weak_label'] for r in items),
                        mixed=sum(r['mixed']==r['weak_label'] for r in items))
    return out


def evaluate(engine,lab,dest):
    import torch
    from safetensors import safe_open
    folder = dest/'real'
    samples = read(folder/'index.json')
    step = read(dest/'decision.json')['step']
    cfg = calibrate(augment(read(dest/f'cal-{step}.json'),lab))
    val = augment(read(dest/'validation.json'),lab)
    cfg['validation'] = buckets(blend(val,cfg['alpha']),cfg['t'])
    save(dest/'policy.json',cfg)
    print('policy',cfg['alpha'],cfg['t'],cfg['validation'],flush=True)
    parents = read(lab/'pilot3/fusion.json')
    alpha = parents['chosen']
    previous = dict(alpha=alpha,t=parents['cal'][str(alpha)]['t'])
    for tag,policy in [('new',cfg),('parent',previous)]:
        if tag=='parent':
            # In-memory evaluation only. Read back the unmodified parent.
            original = lab/'pilot3/candidate'
            with torch.no_grad(),safe_open(original/'adapter_model.safetensors',framework='pt',device='cpu') as f:
                for k,p in engine.params.items():
                    p.copy_(f.get_tensor(k.replace('.default.weight','.weight')))
            engine.verify(original)
        scored = []
        for i in range(0,len(samples),2):
            batch = samples[i:i+2]
            with torch.no_grad():
                logits = engine.batch(folder,batch)
            for r,z in zip(batch,(logits[:,1]-logits[:,0]).tolist()):
                with Image.open(folder/r['file']) as im:
                    q = evidence(im)
                v = (1-policy['alpha'])*z+policy['alpha']*(q-.5)*2
                scored.append(dict(r,z=z,coverage=q,combined=v,mixed=int(v>policy['t'])))
            if i%50==0:
                print(tag,len(scored),flush=True)
        save(dest/f'{tag}-real.json',scored)
        summary = label_audit(scored)
        save(dest/f'{tag}-audit.json',summary)
        print(tag,summary,flush=True)


if __name__=='__main__':
    import sys
    from wall_strip_engine import Engine
    from wall_strip_replay import train
    root,lab,dest = map(Path,sys.argv[1:])
    engine = Engine(root,lab/'pilot3/candidate')
    train(engine,lab,dest)
    evaluate(engine,lab,dest)