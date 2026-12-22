"""Diagnosis only. Count local connections on original vectors without reading layer names."""
import json
from math import hypot
from pathlib import Path
from statistics import median
from collections import Counter
from wall_strip_replay import read,save


def context(lines,values,mid):
    a,b,h = values
    length = b-a
    neighbours = set()
    t_junctions = set()
    offsets = []
    for x,y,u,v,*_ in lines:
        if abs(v-y)<length*.004 and abs(h-y)<length*.13 and min(b,max(x,u))-max(a,min(x,u))>.7*length:
            offsets.append(y-h)
        if abs(x-u)>.015*length or abs(v-y)<.12*length:
            continue
        lo,hi = sorted((y,v))
        if lo>h+.11*length or hi<h-.11*length:
            continue
        if a-.04*length<=x<=b+.04*length:
            neighbours.add(round((x-a)/length,2))
            if (a+.04*length<x<b-.04*length and
                    (lo<h-.2*length or hi>h+.2*length)):
                t_junctions.add(round((x-a)/length,2))
    return dict(relative_length=round(length/mid,3),crossings=len(neighbours),
                interior_branches=len(t_junctions),parallel_runs=len(set(round(h/length,3) for h in offsets)))


def diagnose(lab,dest):
    rows = read(dest/'new-real.json')
    info = []
    for drawing in sorted({r['drawing'] for r in rows}):
        path = (lab/'trace'/(drawing+'.json') if '.' in drawing
                else lab.parent/'Mixed-CAD/cache'/(drawing+'.json'))
        lines = read(path)['lines']
        vertical = [(y,x,v,u) for x,y,u,v,*_ in lines]
        mid = median(hypot(u-x,v-y) for x,y,u,v,*_ in lines)
        if not mid:
            raise ValueError('Invalid line lengths')
        for r in rows:
            if r['drawing']==drawing and r['method']=='parallel':
                ctx = context(vertical if r['vertical'] else lines,r['span'],mid)
                info.append(dict(file=r['file'],kind=r['kind'],**ctx))
    save(dest/'context.json',info)
    for k in ('wall','furniture','dimension'):
        group = [r for r in info if r['kind']==k]
        print(k,len(group),'relative length',median(r['relative_length'] for r in group),
              'T',sum(r['interior_branches']>0 for r in group),
              'crossings',median(r['crossings'] for r in group),
              'shorter than typical',sum(r['relative_length']<1 for r in group))


if __name__=='__main__':
    import sys
    diagnose(*map(Path,sys.argv[1:]))