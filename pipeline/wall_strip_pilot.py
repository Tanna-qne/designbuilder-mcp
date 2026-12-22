"""Local research pilot. Continue the existing PEFT weights on paired wall probes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import time

os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
os.environ['TQDM_DISABLE'] = '1'

from PIL import Image
import torch
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration, BitsAndBytesConfig
from peft import PeftModel
from safetensors import safe_open

PROMPT = ('Inspect the thin red segment on this architectural drawing. Is it on a wall '
          'along its full length? Answer 1 for wall or 0 for empty space. Only one digit.')


def split_samples(rows, split, limit):
    groups = {}
    for r in rows:
        if r['split'] == split:
            groups.setdefault(r['group'],{}).setdefault(r['pair'],[]).append(r)
    rng = random.Random(341)
    keys = sorted(groups)
    rng.shuffle(keys)
    pairs = []
    for k in keys[:limit]:
        pair = groups[k][rng.choice(sorted(groups[k]))]
        if sorted(r['label'] for r in pair) != [0,1]:
            raise ValueError('Expected a matched negative and positive')
        rng.shuffle(pair)
        pairs.append(pair)
    return pairs


def main(root, source, output, steps, focus=False, rank_weight=0.):
    prompt_text = PROMPT
    if focus:
        from wall_strip_focus import PROMPT as prompt_text
    if output.exists():
        raise FileExistsError(output)
    rows = [json.loads(s) for s in (source/'samples.jsonl').read_text('utf8').splitlines()]
    train, val = split_samples(rows,'train',steps),split_samples(rows,'val',16)
    if not train or not val or {p[0]['group'] for p in train} & {p[0]['group'] for p in val}:
        raise ValueError('Missing or overlapping splits')
    torch.manual_seed(341)
    torch.set_num_threads(3)
    if torch.cuda.mem_get_info()[0] < 5*1024**3:
        raise RuntimeError('Less than 5 GiB free, defer this pilot')
    output.mkdir(parents=True)
    proc = AutoProcessor.from_pretrained(root/'base',local_files_only=True,backend='torchvision')
    digits = [proc.tokenizer.encode(str(i),add_special_tokens=False) for i in (0,1)]
    if not all(len(row)==1 for row in digits):
        raise ValueError('Expected single-token answers')
    ids = [r[0] for r in digits]
    msg = [{'role':'user','content':[{'type':'image'},{'type':'text','text':prompt_text}]}]
    prompt = proc.apply_chat_template(msg,tokenize=False,add_generation_prompt=True)
    q = BitsAndBytesConfig(load_in_4bit=True,bnb_4bit_compute_dtype=torch.float16,
        bnb_4bit_quant_type='nf4',bnb_4bit_use_double_quant=True)
    base = Qwen2_5_VLForConditionalGeneration.from_pretrained(root/'base',local_files_only=True,
        device_map={'':0},dtype=torch.float16,quantization_config=q,attn_implementation='sdpa')
    model = PeftModel.from_pretrained(base,str(root/'adapter'),is_trainable=True,local_files_only=True)
    weights = dict(model.named_parameters())
    adapter = root/'adapter'/'adapter_model.safetensors'
    with safe_open(adapter,framework='pt',device='cpu') as f:
        for key in f.keys():
            p = weights[key.removesuffix('.weight')+'.default.weight']
            if not torch.equal(p.detach().cpu(),f.get_tensor(key).to(p.dtype)):
                raise RuntimeError('Adapter mismatch')
        matched = len(f.keys())
    # Limit backward to the last four text blocks. No reinitialization or merge.
    trainable = {}
    for name,param in weights.items():
        use = ('.lora_' in name and 'language_model.layers.' in name and
               any(f'.layers.{n}.' in name for n in range(32,36)))
        param.requires_grad_(use)
        if use:
            trainable[name] = param
    if not trainable or any(p.dtype!=torch.float32 for p in trainable.values()):
        raise RuntimeError('Unexpected adapter parameters')
    print('matched',matched,'tuning',len(trainable),'tensors',flush=True)
    snapshot = {k:v.detach().cpu().clone() for k,v in trainable.items()}
    model.eval()  # deterministic paired test, no dropout even during backward
    opt = torch.optim.AdamW(trainable.values(),lr=0.00008,weight_decay=0.)
    def score(pair):
        images = []
        for r in pair:
            with Image.open(source/r['image']) as im:
                images.append(im.convert('RGB'))
        inp = proc(text=[prompt]*2,images=images,padding=True,return_tensors='pt').to('cuda:0')
        logits = model(**inp,use_cache=False,logits_to_keep=1).logits[:,-1,ids].float()
        labels = torch.tensor([r['label'] for r in pair],device='cuda:0')
        return logits,labels
    def measure(tag):
        by_pair = []
        with torch.no_grad():
            for pair in val:
                logits,y = score(pair)
                scores = (logits[:,1]-logits[:,0]).tolist()
                by_pair.append(dict(pair=pair[0]['pair'],correct=int((logits.argmax(1)==y).sum()),
                    margin=scores[y.tolist().index(1)]-scores[y.tolist().index(0)],scores=scores,
                    labels=y.tolist()))
        result = dict(correct=sum(r['correct'] for r in by_pair),total=2*len(val),
                      ranked=sum(r['margin']>0 for r in by_pair),pairs=len(val))
        print(tag,result,flush=True)
        (output/(tag+'.json')).write_text(json.dumps(by_pair,indent=2),'utf8')
        return result
    before = measure('before')
    losses = []
    checkpoints = {}
    for i,pair in enumerate(train,1):
        opt.zero_grad(set_to_none=True)
        logits,y = score(pair)
        loss = torch.nn.functional.cross_entropy(logits,y)
        if rank_weight:
            # Relative preference between the true wall and its displaced twin.
            margins = logits[:,1]-logits[:,0]
            ranking = torch.nn.functional.cross_entropy(margins[None,:],y.argmax().view(1))
            loss = loss + rank_weight * ranking
        loss.backward()
        norm = torch.nn.utils.clip_grad_norm_(list(trainable.values()),1.,error_if_nonfinite=True)
        opt.step()
        losses.append(float(loss.detach()))
        if i==1 or i%4==0:
            print('step',i,'loss',losses[-1],'norm',float(norm),flush=True)
        if focus and i==24 and len(train)>24:
            checkpoints['step24'] = measure('step24')
    after = measure('after')
    changed = sum(not torch.equal(snapshot[k],v.detach().cpu()) for k,v in trainable.items())
    if not changed:
        raise ValueError('No weight changed')
    model.save_pretrained(output/'candidate',safe_serialization=True)
    with safe_open(output/'candidate'/'adapter_model.safetensors',framework='pt',device='cpu') as f:
        if len(f.keys()) != matched:
            raise ValueError('Incomplete saved adapter')
        for key in f.keys():
            if not torch.equal(weights[key.removesuffix('.weight')+'.default.weight'].detach().cpu(),f.get_tensor(key)):
                raise ValueError('Saved adapter mismatch')
    report = dict(before=before,after=after,steps=len(losses),loss=losses,changed=changed,matched=matched,
        prompt=prompt_text,rank_weight=rank_weight,checkpoints=checkpoints,training=[p[0]['pair'] for p in train],validation=[p[0]['pair'] for p in val],
        parent_sha256=hashlib.sha256(adapter.read_bytes()).hexdigest(),research_only=True,
        peak_allocated_MiB=torch.cuda.max_memory_allocated()//1048576)
    (output/'metrics.json').write_text(json.dumps(report,indent=2),'utf8')
    print('verified',changed,'changed',matched,'saved',flush=True)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ['root','source','output']:
        cli.add_argument(key,type=Path)
    cli.add_argument('--steps',type=int,default=24)
    cli.add_argument('--focus',action='store_true')
    cli.add_argument('--rank-weight',type=float,default=0.)
    args = cli.parse_args()
    main(args.root,args.source,args.output,args.steps,args.focus,args.rank_weight)