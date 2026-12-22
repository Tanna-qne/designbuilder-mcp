"""Compare fixed paired-view semantic IDs to frozen CAD layer hints and LoRA votes."""
from collections import Counter,defaultdict
from pathlib import Path
import json
import math
import sys

from cad_vector_merge import backproject, WALL, FURNITURE


def read(path):
    return json.loads(path.read_text('utf8'))


def pooled(scores):
    if not scores or any(len(s)!=35 or not all(math.isfinite(v) and v>=0 for v in s) for s in scores):
        raise ValueError('Invalid semantic scores')
    # Equal weight per candidate primitive and view, independent of score magnitude.
    sums = [math.fsum(s) for s in scores]
    if min(sums)<=0:
        raise ValueError('No class mass')
    votes = [math.fsum(s[j]/z for s,z in zip(scores,sums))/len(scores) for j in range(35)]
    return max(range(35),key=votes.__getitem__)


def compare(rows,key):
    def correct(r):
        return bool(r[key])==bool(r['weak_label'])
    def count(group):
        return sum(map(correct,group))
    sources = defaultdict(list)
    for r in rows:
        sources[r['source']].append(r)
    groups = {k:[r for r in rows if r['kind']==k or r['method']==k]
              for k in ['wall','furniture','dimension','parallel','edge']}
    tp = count(groups['wall'])
    tn = count(groups['furniture'])+count(groups['dimension'])
    return dict(total=count(rows),**{k:count(v) for k,v in groups.items()},
                balanced=.5*(tp/len(groups['wall'])+tn/(len(rows)-len(groups['wall']))),
                macro=sum(count(v)/len(v) for v in sources.values())/len(sources))


def paired(rows,left,right):
    groups = defaultdict(int)
    for r in rows:
        groups[r['source']] += int(r[left]==r['weak_label'])-int(r[right]==r['weak_label'])
    return [sum(v>0 for v in groups.values()),sum(v==0 for v in groups.values()),sum(v<0 for v in groups.values())]


def furniture_check(wall, category):
    """Exploratory veto only. Never promote a non-wall to a wall."""
    return bool(wall) and category not in FURNITURE


def evaluate(lab,root):
    original = lab/'pilot4'
    ctx = lab/'context5'
    items = read(ctx/'exchange.json')
    old = read(original/'parent-real.json')
    cur = read(original/'new-real.json')
    base = read(original/'real/index.json')
    if len(old)!=len(cur) or len(cur)!=len(base):
        raise ValueError('Missing baseline rows')
    scores = defaultdict(list)
    ids = {}
    for w in items:
        name = w['window']
        out = read(root/'outputs'/(name+'.json'))
        m = read(ctx/'exchange/mapping'/(name+'.json'))
        if m['target']!=out['target'] or len(out['scores'])!=len(m['target']):
            raise ValueError('Mismatched element')
        ids[name] = out['ids']
        for i,ss in zip(m['target'],out['scores']):
            if pooled([ss])!=out['ids'][i]:
                raise ValueError('Target class mismatch')
        scores[w['probe']].append(out['scores'])
    strict = {r['file']:r for r in backproject(ctx,ids)}
    widepath = root/'wide/predictions.json'
    wide = read(widepath) if widepath.exists() else None
    files = {r['file'] for r in base}
    if len(files)!=len(base) or files!=set(strict) or (wide is not None and files!=set(wide)):
        raise ValueError('Mismatched probe sets')
    rows = []
    for a,b,r in zip(old,cur,base):
        file = r['file']
        for prev in [a,b]:
            if any(r[k]!=prev[k] for k in ('file','drawing','weak_label','sha256','crop_hash','layer')):
                raise ValueError('Baseline order changed')
        two = scores[file]
        if len(two)!=2 or len(two[0])!=len(two[1]):
            raise ValueError('Missing window or line')
        label = pooled(two[0]+two[1])
        views = [pooled(x) for x in two]
        row = dict(file=file,drawing=r['drawing'],source=r['source'],layer=r['layer'],kind=r['kind'],
                   weak_label=r['weak_label'],method=r['method'],pair=r['method']=='parallel',
                   v3=a['z']>0,mixed3=bool(a['mixed']),v4=b['z']>0,mixed=bool(b['mixed']),sym=label==WALL,
                   facade=label in (32,33),category=label,windows=views,
                   strict=strict[file]['decision'],strict_wall=strict[file]['decision']=='wall')
        if wide is not None:
            extra = wide[file]
            if len(extra['scores'])!=len(two[0]):
                raise ValueError('Wide probe mismatch')
            row.update(wide=pooled(extra['scores'])==WALL,scale=extra['factor'],
                       wide_category=pooled(extra['scores']),multi=pooled(two[0]+two[1]+extra['scores'])==WALL)
            for key in ['mixed','pair','sym']:
                row[key+'_keep'] = furniture_check(row[key], row['wide_category'])
        rows.append(row)
    methods = ['pair','v3','mixed3','v4','mixed','sym','facade','strict_wall']
    if wide is not None:
        methods += ['wide','multi','mixed_keep','pair_keep','sym_keep']
    metrics = {k:compare(rows,k) for k in methods}
    results = dict(n=len(rows),drawings=len({r['drawing'] for r in rows}),
                   sources=len({r['source'] for r in rows}),windows=len(ids),methods=metrics,
                   win_tie_loss={k:paired(rows,'sym',k) for k in ['v3','v4','mixed','pair']},
                   disagreements=sum((r['windows'][0]==32)!=(r['windows'][1]==32) for r in rows),
                   strict=Counter(r['strict'] for r in rows))
    for key in ['category']+(['wide_category'] if wide else []):
        hist = {k:Counter(r[key] for r in rows if r['kind']==k) for k in ['wall','furniture','dimension']}
        results[key] = dict(hist=hist,furniture=sum(n for c,n in hist['furniture'].items() if c in FURNITURE))
    if wide:
        results['check_win_tie_loss'] = {k:paired(rows,k+'_keep',k) for k in ['mixed','pair','sym']}
        results['scales']=Counter(r['scale'] for r in rows)
    for name,values in [('classes',ids),('paired',rows),('metrics',results)]:
        (root/(name+'.json')).write_text(json.dumps(values,ensure_ascii=False,indent=1),'utf8')
    for key,values in metrics.items():
        print(key,*[values[k] for k in ('wall','furniture','dimension','total','parallel')],round(values['balanced'],3))
    print('wins',results['win_tie_loss'],'views',results['disagreements'],'strict',results['strict'])
    print('furniture',results['category']['furniture'],results['category']['hist']['furniture'])
    if wide:
        print('wide',results['wide_category']['furniture'],results['scales'])


if __name__=='__main__':
    evaluate(*map(Path,sys.argv[1:]))