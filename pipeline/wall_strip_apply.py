"""Score unlabeled, already-centered wall crops with an offline experiment."""
import argparse
import json
from pathlib import Path
from PIL import Image
from wall_strip_fusion import evidence, blend


def decision(z, coverage, alpha, threshold):
    if not 0<=alpha<=1 or not 0<=coverage<=1:
        raise ValueError("Invalid evidence or weight")
    value = blend([dict(z=z,coverage=coverage)],alpha)[0]['z']
    return dict(logit_difference=z,coverage=coverage,combined=value,threshold=threshold,
                wall_candidate=value>threshold,review_only=True)


def run(model,experiment,images,output):
    import torch
    from wall_strip_engine import Engine
    policy = json.loads((experiment/'fusion.json').read_text('utf8'))
    alpha = policy['chosen']
    threshold = policy['cal'][str(alpha)]['t']
    if output.exists():
        raise FileExistsError(output)
    files = sorted(images.glob('*.png'))
    if not files:
        raise ValueError('Expected focus_view PNGs')
    if policy['step']==0:
        raise ValueError('No continuation selected')
    engine = Engine(model,experiment/'candidate')
    result = {}
    with torch.no_grad():
        for i in range(0,len(files),2):
            batch = files[i:i+2]
            coverage = []
            for p in batch:
                with Image.open(p) as im:
                    if im.size!=(336,168):
                        raise ValueError('Expected focus_view at 336 x 168')
                    coverage.append(evidence(im))
            logits = engine.batch(images,[dict(file=p.name) for p in batch])
            for p,c,z in zip(batch,coverage,(logits[:,1]-logits[:,0]).tolist()):
                result[p.name] = decision(z,c,alpha,threshold)
    with output.open('x',encoding='utf8') as f:
        json.dump(result,f,indent=2)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('model','experiment','images','output'):
        parser.add_argument(key,type=Path)
    run(**vars(parser.parse_args()))