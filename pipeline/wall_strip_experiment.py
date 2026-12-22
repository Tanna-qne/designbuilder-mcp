"""Tune operating points on distinct development sites, score fixed validation later."""
from collections import Counter
import json
import math
import random


def score(rows, threshold):
    errors = Counter()
    for row in rows:
        if int(row['z']>threshold)!=row['label']:
            errors['miss' if row['label'] else 'false']+=1
    return dict(correct=len(rows)-sum(errors.values()),n=len(rows),
                miss=errors['miss'],false=errors['false'])


def bisect_threshold(rows):
    """Find the crossing of false positives and misses on balanced pairs."""
    if (not rows or any(r['split']!='cal' or not math.isfinite(r['z']) for r in rows)
            or sum(r['label'] for r in rows)*2!=len(rows)):
        raise ValueError('Need balanced calibration samples')
    points = sorted({r['z'] for r in rows})
    grid = [points[0]-1]+[(x+y)/2 for x,y in zip(points,points[1:])]+[points[-1]+1]
    lo,hi = 0,len(grid)-1
    trace = []
    while hi-lo>1:
        mid = (hi+lo)//2
        result = score(rows,grid[mid])
        trace.append(dict(low=grid[lo],high=grid[hi],threshold=grid[mid],**result))
        if result['false']>result['miss']:
            lo = mid
        else:
            hi = mid
    def cost(t):
        s = score(rows,t)
        return max(s['false'],s['miss']),-s['correct'],abs(t)
    return min([0.,grid[lo],grid[hi]],key=cost),trace


def train(engine,lab,dest):
    import torch
    data = lab/'clutter'
    rows = json.loads((data/'rows.json').read_text())
    groups = {k:{r['group'] for r in rows if r['split']==k} for k in ('fit','cal','val')}
    if any(groups[a]&groups[b] for a,b in [('fit','cal'),('fit','val'),('val','cal')]):
        raise ValueError('Site overlap')
    fit = [r for r in rows if r['split']=='fit']
    snapshots,stats = {},{}
    def save(name,obj):
        (dest/(name+'.json')).write_text(json.dumps(obj,indent=1,allow_nan=False),'utf8')

    @torch.no_grad()
    def measure(split,step):
        todo = [r for r in rows if r['split']==split]
        scores = []
        for i in range(0,len(todo),2):
            batch = todo[i:i+2]
            logits = engine.batch(data,batch)
            for r,z in zip(batch,(logits[:,1]-logits[:,0]).tolist()):
                scores.append(dict(**r,z=z))
        save(f'{split}-{step}',scores)
        return scores

    def checkpoint(step):
        snapshots[step] = {k:p.detach().cpu().clone() for k,p in engine.params.items()}
        cal = measure('cal',step)
        threshold,trace = bisect_threshold(cal)
        stats[step] = dict(raw=score(cal,0),adjusted=score(cal,threshold),threshold=threshold)
        save(f'search-{step}',trace)
        save('calibration',stats)
        print(step,stats[step],flush=True)

    def restore(step):
        with torch.no_grad():
            for k,p in engine.params.items():
                p.copy_(snapshots[step][k])

    checkpoint(0)
    opt = torch.optim.AdamW(engine.params.values(),lr=0.00004,weight_decay=0.)
    rng = random.Random(6282)
    losses = []
    for i in range(0,len(fit),2):
        batch = fit[i:i+2]
        if batch[0]['plan']!=batch[1]['plan'] or [r['label'] for r in batch]!=[0,1]:
            raise ValueError('Broken pair')
        rng.shuffle(batch)
        opt.zero_grad(set_to_none=True)
        logits = engine.batch(data,batch)
        y = torch.tensor([r['label'] for r in batch],device='cuda:0')
        delta = logits[:,1]-logits[:,0]
        ce = torch.nn.functional.cross_entropy
        loss = ce(logits,y)+.5*ce(delta[None,:],y.argmax().view(1))
        loss.backward()
        torch.nn.utils.clip_grad_norm_(list(engine.params.values()),1.,error_if_nonfinite=True)
        opt.step()
        losses.append(loss.item())
        step = len(losses)
        if step%8==0:
            print('step',step,round(losses[-1],4),flush=True)
        if step in (32,64):
            checkpoint(step)
    # Select by calibration only, preferring the earlier checkpoint on ties.
    chosen = max(stats,key=lambda s:stats[s]['adjusted']['correct'])
    save('decision',dict(chosen=chosen,losses=losses,sites={k:sorted(v) for k,v in groups.items()}))
    report = {}
    for step in dict.fromkeys((0,chosen,64)):
        restore(step)
        if step==chosen and chosen>0:
            engine.model.save_pretrained(dest/'candidate',safe_serialization=True)
            engine.verify(dest/'candidate')
        val = measure('val',step)
        threshold = stats[step]['threshold']
        buckets = {'original':[r for r in val if r['original']],'all':val}
        for r in val:
            buckets.setdefault(r['kind']+'-'+r['style'],[]).append(r)
        report[step] = {key:dict(raw=score(v,0),adjusted=score(v,threshold)) for key,v in buckets.items()}
        save('results',report)
        print('validation',step,report[step]['all'],flush=True)