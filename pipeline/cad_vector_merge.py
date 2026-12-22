"""Map per-element model class IDs back to the original probes, without reading labels.

Input is a JSON object keyed by window, with an ordered array of zero-based
class IDs per window. Exclude padding, and pool any point logits per element
before calling this tool. Missing windows are never counted as correct.
"""
import json
from collections import defaultdict
from pathlib import Path
import sys
from cad_vector_exchange import load

WALL = 32
FURNITURE = {10,11,12,13,14,15,16,30}


def summarize(votes):
    labels = [item for row in votes for item in row]
    if not labels or any(type(v)!=int or not 0<=v<=35 for v in labels):
        raise ValueError('Expected class IDs in 0..35')
    # Keep disagreement visible. Background is not a dimension prediction.
    if all(v==WALL for v in labels):
        return 'wall'
    if all(v in FURNITURE for v in labels):
        return 'furniture'
    if all(v==35 for v in labels):
        return 'background'
    if len(set(labels))==1:
        return 'other'
    return 'review'


def backproject(output,predictions):
    records = load(output/'exchange.json')
    if len(predictions)!=len(records) or set(predictions)!={x['window'] for x in records}:
        raise ValueError('Window set mismatch')
    groups = defaultdict(list)
    for r in records:
        name = r['window']
        m = load(output/'exchange/mapping'/(name+'.json'))
        ids = predictions[name]
        if (not isinstance(ids,list) or len(ids)!=r['segments']
                or any(type(v)!=int or not 0<=v<=35 for v in ids)
                or [m['source'][i] for i in m['target']]!=r['ids']):
            raise ValueError('Class count, range or primitive mapping mismatch')
        groups[r['probe']].append((r['ids'],[ids[i] for i in m['target']]))
    results = []
    for key,group in groups.items():
        if len(group)!=2 or group[0][0]!=group[1][0]:
            raise ValueError('Views do not match')
        votes = [g[1] for g in group]
        results.append(dict(file=key,ids=group[0][0],votes=votes,decision=summarize(votes)))
    return results


if __name__=='__main__':
    folder,source,dest = map(Path,sys.argv[1:])
    result = backproject(folder,load(source))
    with dest.open('x',encoding='utf8') as file:
        json.dump(result,file,indent=1)