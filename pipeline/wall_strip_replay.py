"""Continue a local adapter with clean paired replay and furniture distractors."""
from collections import defaultdict
import json
from pathlib import Path
import random
from PIL import Image

from wall_strip_clutter import clutter
from wall_strip_experiment import bisect_threshold, score
from wall_strip_focus import focus_view


def read(path):
    return json.loads(path.read_text('utf8'))


def save(path,obj):
    path.write_text(json.dumps(obj,indent=1,allow_nan=False),'utf8')


def prepare(lab,dest):
    pairs = defaultdict(dict)
    for line in (lab/'focus/samples.jsonl').read_text('utf8').splitlines():
        r = json.loads(line)
        if r['split']=='train':
            pairs[r['pair']][r['label']] = r
    training = read(lab/'pilot2/metrics.json')['training']
    occupied = {r['group'] for r in read(lab/'clutter/rows.json') if r['split']!='fit'}
    out = []
    for i,p in enumerate(training):
        rows = pairs[p]
        if rows[0]['group'] in occupied or rows[1]['group']!=rows[0]['group']:
            raise ValueError('Site overlap')
        # Repeat clean double walls, interleave solid negatives and positive controls.
        mode = i%8
        style = 'line' if mode in (0,2,4,6) else 'solid'
        kind = 'furniture' if mode in (1,3,5) else ('dimension' if mode==7 and i%16==7 else 'clean')
        with Image.open(lab.parent/'Swiss-Expansion'/style/(p+'.png')) as im:
            for y in (0,1):
                r = rows[y]
                pts = [(x+r['offset'][0],v+r['offset'][1]) for x,v in r['local_xy']]
                view = focus_view(im,pts)
                # Some true walls have clutter exactly on the queried line too.
                near = y and (i//8)%2==0
                img = clutter(view,kind,near,p+'-replay',((i//8)+mode//2)%2)
                name = f'fit-{i}-{y}.png'
                img.save(dest/name)
                out.append(dict(group=r['group'],plan=p,label=y,kind=kind,style=style,file=name))
    save(dest/'fit.json',out)
    (dest/'attribution.txt').write_text((lab/'clutter/attribution.txt').read_text('utf8')+
        'Additional simulated clutter on true walls, and replay of clean double-line crops.\n','utf8')
    return out


def buckets(rows,t=0.):
    grouped = defaultdict(list)
    for r in rows:
        grouped['all'].append(r)
        grouped[r['kind']+'-'+r['style']].append(r)
        if r['original']:
            grouped['original'].append(r)
    return {k:score(v,t) for k,v in grouped.items()}


def preference(item):
    # Include both target families and penalise one-sided classifiers.
    q = item['adjusted']
    return (q['all']['correct']+q['clean-line']['correct']+q['furniture-solid']['correct'],
            min(q['clean-line']['correct'],q['furniture-solid']['correct']),q['all']['correct'])


def train(engine,lab,dest):
    import torch
    fit = prepare(lab,dest)
    table = read(lab/'clutter/rows.json')
    cal = [r for r in table if r['split']=='cal']
    val = [r for r in table if r['split']=='val']
    sets = [{r['group'] for r in X} for X in [fit,cal,val]]
    if sum(map(len,sets))!=len(set.union(*sets)) or len(fit)!=128:
        raise ValueError('Invalid split')
    @torch.no_grad()
    def measure(rows):
        out = []
        for i in range(0,len(rows),2):
            batch = rows[i:i+2]
            logits = engine.batch(lab/'clutter',batch)
            out.extend(dict(r,z=z) for r,z in zip(batch,(logits[:,1]-logits[:,0]).tolist()))
        return out

    snapshots,stats = {},{}
    def checkpoint(step):
        snapshots[step] = {k:p.detach().cpu().clone() for k,p in engine.params.items()}
        scored = measure(cal) if step else read(lab/'pilot3/cal-64.json')
        if [r['file'] for r in scored]!=[r['file'] for r in cal]:
            raise ValueError('Stale calibration samples')
        t,trace = bisect_threshold(scored)
        stats[step] = dict(t=t,raw=buckets(scored),adjusted=buckets(scored,t),search=trace)
        save(dest/f'cal-{step}.json',scored)
        save(dest/'calibration.json',stats)
        print('cal',step,t,preference(stats[step]),flush=True)
    checkpoint(0)
    opt = torch.optim.AdamW(engine.params.values(),lr=.000036,weight_decay=0.)
    rng = random.Random(7728)
    losses = []
    for i in range(0,len(fit),2):
        batch = fit[i:i+2]
        rng.shuffle(batch)
        opt.zero_grad(set_to_none=True)
        logits = engine.batch(dest,batch)
        y = torch.tensor([r['label'] for r in batch],device='cuda:0')
        ce = torch.nn.functional.cross_entropy
        loss = ce(logits,y)+.75*ce((logits[:,1]-logits[:,0])[None,:],y.argmax().view(1))
        loss.backward()
        torch.nn.utils.clip_grad_norm_(list(engine.params.values()),1.,error_if_nonfinite=True)
        opt.step()
        losses.append(loss.item())
        step = len(losses)
        if step%8==0:
            print('step',step,round(losses[-1],4),flush=True)
        if step in (16,32,64):
            checkpoint(step)
    best = max(stats,key=lambda k:preference(stats[k]))
    save(dest/'decision.json',dict(step=best,loss=losses))
    with torch.no_grad():
        for k,p in engine.params.items():
            p.copy_(snapshots[best][k])
    if best:
        engine.model.save_pretrained(dest/'candidate',safe_serialization=True)
        engine.verify(dest/'candidate')
    scored = measure(val) if best else read(lab/'pilot3/val-64.json')
    save(dest/'validation.json',scored)
    save(dest/'results.json',dict(raw=buckets(scored),adjusted=buckets(scored,stats[best]['t'])))
    print('validation',best,buckets(scored),flush=True)