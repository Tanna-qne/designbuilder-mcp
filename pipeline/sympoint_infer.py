"""Offline single-window SymPoint V2 semantic inference. No reference labels as features."""
import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import torch
import yaml
from sympoint_prepare import WEIGHTS


def model_at(root):
    sys.path.insert(0,str(root/'runtime'))
    from svgnet.model.svgnet import SVGNet
    from svgnet.data.svg3 import SVGDataset
    from modules.pointops.functions import pointops

    if hashlib.sha256((root/'best.pth').read_bytes()).hexdigest()!=WEIGHTS:
        raise ValueError('Unexpected weights')
    cfg = yaml.safe_load((root/'model.yaml').read_text('utf8'))
    net = SVGNet(SimpleNamespace(**cfg['model']))
    ck = torch.load(root/'best.pth',map_location='cpu',weights_only=True)
    state = {k:v for k,v in ck['net'].items() if not k.startswith('criterion.')}
    print('checkpoint',len(state),'epoch',ck['epoch'],'skipped loss keys',set(ck['net'])-set(state),flush=True)
    net.load_state_dict(state,strict=True)
    net.cuda()
    net.eval()
    print('strict load OK',flush=True)
    dataset = SVGDataset.__new__(SVGDataset)
    dataset.data_norm = cfg['data']['test']['data_norm']
    return net,dataset,pointops


def forward(net,dataset,path,idx):
    coords,feats,labels,lengths,layers = dataset.load(str(path),idx)
    n = int((lengths>0).sum())
    batch = dataset.transform_test(coords,feats,labels,lengths,layers)
    p,x,_,o,_,ids = (v.cuda() for v in dataset.collate_fn([batch]))
    stage = net.backbone({'inputs':dict(p_out=p,f_out=x,offset=o)})
    out = net.decoder(stage,ids)
    scores = net.semantic_inference(out['pred_logits'],out['pred_masks'])[:n]
    if scores.shape!=(n,35) or not torch.isfinite(scores).all():
        raise ValueError(f'Invalid prediction {path} {scores.shape}')
    return scores


@torch.inference_mode()
def main(lab,root):
    torch.set_num_threads(3)
    torch.manual_seed(341)
    start = time.monotonic()
    print(torch.__version__,torch.cuda.get_device_name(),torch.cuda.mem_get_info()[0]>>20,flush=True)
    net,dataset,ops = model_at(root)
    folder=lab/'context5'
    windows=json.loads((folder/'exchange.json').read_text())
    dest=root/'outputs'
    dest.mkdir(exist_ok=True)
    for idx,r in enumerate(windows):
        name=r['window']
        target=dest/(name+'.json')
        path=folder/'exchange/sym/test'/(name+'_s2.json')
        scores=forward(net,dataset,path,idx)
        if len(scores)!=r['segments']:
            raise ValueError('Misaligned vectors')
        values=scores.argmax(1).tolist()
        ids=json.loads((folder/'exchange/mapping'/(name+'.json')).read_text())['target']
        result=dict(ids=values,target=ids,scores=scores[ids].tolist())
        target.write_text(json.dumps(result,allow_nan=False),'utf8')
        if idx<3 or (idx+1)%25==0 or idx==len(windows)-1:
            print(name,len(values),[values[i] for i in ids],round(time.monotonic()-start,1),torch.cuda.max_memory_allocated()>>20,flush=True)


if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))