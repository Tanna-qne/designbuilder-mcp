"""Untrained context ablations. Never pass layer names or reference labels to infer()."""
from collections import Counter,defaultdict
from pathlib import Path
import sys
import math
from cad_vector_exchange import load,dump


def features(coords,layer_ids,target,owners):
    x,y,u,v = coords[target[0]]
    if abs(y-v)>abs(x-u):
        coords = [(b,a,d,c) for a,b,c,d in coords]
    a = max(min(coords[j][0],coords[j][2]) for j in target)
    b = min(max(coords[j][0],coords[j][2]) for j in target)
    span = b-a
    h = sum((coords[i][1]+coords[i][3])/2 for i in target)/len(target)
    dist = abs(coords[target[-1]][1]-coords[target[0]][1])
    layers = {layer_ids[i] for i in target}
    nearby,network,perpendicular,continuations = 0,0,0,0
    lengths = []
    for j,(x,y,u,v) in enumerate(coords):
        if layer_ids[j] not in layers:
            continue
        length = math.hypot(u-x,v-y)
        lengths.append(length)
        if j in target:
            continue
        if length >= .7*span:
            network += 1
        if abs(v-y)<.015*span and min(abs(x-a),abs(u-a),abs(x-b),abs(u-b))<.18*span:
            if abs(abs(y-h)-dist/2)<.02*span and length>.25*span:
                continuations+=1
        if abs(x-u)<.015*span and a-.16*span<x<b+.16*span:
            if min(y,v)<=h+dist and max(y,v)>=h-dist:
                if length>=.32*span:
                    perpendicular+=1
                elif length<.24*span:
                    nearby+=1
    instances = {owners[j] for j in target}
    grouped = None not in instances and len(instances)==1
    extent = 1e9
    if grouped:
        xy = [(x,y) for j,seg in enumerate(coords) if owners[j] in instances
              for x,y in (seg[:2],seg[2:])]
        extent = max(max(col)-min(col) for col in zip(*xy))/span
    return dict(pair=len(target)==2,compact=grouped and extent<2.4,
                long=network,short=nearby,cross=perpendicular,continuations=continuations,
                layer_share=sum(t>=.5*span for t in lengths)/len(lengths))


def infer(windows,use_layers=True,use_blocks=True):
    evidence = []
    for coords,layers,target,owners in windows:
        f = features(coords,layers if use_layers else [1]*len(coords),target,owners)
        # Diagnostic score only. Fixed cutoffs, no fitting on the transfer set.
        score = (-1. if not f['pair'] else .25 + .35*(f['cross']>=2)
                 + .2*(f['continuations']>=2) + .2*(f['long']>=4)
                 + .15*(f['layer_share']>=.25) - .25*(f['short']>=3)
                 - .75*(use_blocks and f['compact']))
        evidence.append(dict(**f,score=round(score,3)))
    return sum(e['score'] for e in evidence)/len(evidence),evidence


def evaluate(lab,output):
    meta = load(output/'exchange.json')
    probes = load(lab/'pilot4/real/index.json')
    pairs = defaultdict(list)
    dest = output/'exchange'
    for item in meta:
        pairs[item['probe']].append(item)
    rows = []
    for drawing in sorted({p['drawing'] for p in probes}):
        trace = load(output/'trace'/(drawing+'.json'))
        for p in probes:
            if p['drawing']!=drawing:
                continue
            group = pairs[p['file']]
            if len(group)!=2 or group[0]['ids']!=group[1]['ids']:
                raise ValueError('Target mapping mismatch')
            windows = []
            for item in group:
                stem = item['window']
                data = load(dest/'sym/test'/(stem+'_s2.json'))
                m = load(dest/'mapping'/(stem+'.json'))
                coords = [q[:2]+q[-2:] for q in data['args']]
                owners = [trace['line_owners'][j] for j in m['source']]
                windows.append((coords,data['layerIds'],m['target'],owners))
            value,evidence = infer(windows)
            row = dict(file=p['file'],drawing=drawing,kind=p['kind'],method=p['method'],
                       local=infer(windows,False,False)[0],layers=infer(windows,True,False)[0],
                       context=value,evidence=evidence,weak=p['weak_label'])
            rows.append(row)
    result = {}
    for key in ('local','layers','context'):
        result[key] = {}
        for name in ('wall','furniture','dimension','parallel','edge','all'):
            part = [r for r in rows if name in (r['kind'],r['method'],'all')]
            result[key][name] = [sum((r[key]>=.5)==r['weak'] for r in part),len(part)]
    dump(output/'scores.json',rows)
    dump(output/'audit.json',result)
    print(result)
    print('compact',Counter(r['kind'] for r in rows if any(e['compact'] for e in r['evidence'])))
    print('matched',len(rows),len(pairs))


if __name__=='__main__':
    evaluate(*map(Path,sys.argv[1:]))