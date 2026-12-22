"""Extra single-window scale check for SymPoint. Uses the same target indices."""
import sys
from pathlib import Path
import math
import numpy as np
from cad_vector_exchange import load,dump,window


def build(lab,root):
    prev = lab/'context5'
    meta = load(prev/'exchange.json')
    probes = load(lab/'pilot4/real/index.json')
    dest = root/'wide'
    dest.mkdir(exist_ok=True)
    rows = []
    for drawing in sorted({r['drawing'] for r in meta}):
        data = load(prev/'trace'/(drawing+'.json'))
        for r in meta:
            if r['drawing']!=drawing or not r['window'].endswith('a'):
                continue
            name = r['window'][:4]
            probe = probes[int(name)]
            if probe['file']!=r['probe']:
                raise ValueError('Probe mismatch')
            a,b,h = probe['span']
            for factor in (3.,2.,1.):
                dx = (b-a)*(factor-1)/2
                segs,layers,mapping = window(data,dict(probe,span=(a-dx,b+dx,h)),r['ids'],0)
                if len(segs)<=3800:
                    break
            n = len(segs)
            args = (segs[:,:1]+(segs[:,1:]-segs[:,:1])*np.arange(4)[None,:,None]/3)
            sym = dict(args=args.reshape(n,8).tolist(),width=140,height=140,
                       lengths=[math.dist(*p) for p in segs],layerIds=layers,commands=[0]*n,
                       semanticIds=[35]*n,instanceIds=[-1]*n,rgb=[[0,0,0]]*n,
                       widths=[1.]*n,boxes=[],obj_cts=[])
            dump(dest/(name+'_s2.json'),sym)
            rows.append(dict(name=name,probe=r['probe'],n=n,target=mapping['target'],factor=factor))
    dump(dest/'manifest.json',rows)
    return rows


def run(lab,root):
    import torch
    from sympoint_infer import model_at,forward
    torch.manual_seed(341)
    torch.set_num_threads(3)
    net,dataset,_ = model_at(root)
    rows = build(lab,root)
    dest = root/'wide'
    output = {}
    with torch.inference_mode():
        for i,r in enumerate(rows):
            scores = forward(net,dataset,dest/(r['name']+'_s2.json'),i)
            if len(scores)!=r['n']:
                raise ValueError('Mismatch')
            output[r['probe']] = dict(scores=scores[r['target']].tolist(),factor=r['factor'])
            if i%40==0:
                print(i+1,len(scores),flush=True)
    dump(dest/'predictions.json',output)
    print('Completed',len(output),flush=True)


if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))