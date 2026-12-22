"""Offline continuation of the verified wall-strip adapter, using matched clutter pairs."""
import json
import os
from pathlib import Path
import sys
import time

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["TQDM_DISABLE"] = "1"

from PIL import Image
import torch
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration, BitsAndBytesConfig
from peft import PeftModel
from safetensors import safe_open
from wall_strip_focus import PROMPT


class Engine:
    def __init__(self, root, adapter):
        torch.manual_seed(341)
        torch.set_num_threads(3)
        free,total = torch.cuda.mem_get_info()
        print("Free MiB", free>>20, flush=True)
        if free < 3150*1048576:
            raise RuntimeError("GPU busy")
        torch.cuda.set_per_process_memory_fraction(min(3400*1048576,free-380*1048576)/total)
        self.proc = AutoProcessor.from_pretrained(root/'base',local_files_only=True,backend='torchvision')
        self.ids = [self.proc.tokenizer.encode(str(i),add_special_tokens=False)[0] for i in (0,1)]
        msg = [{'role':'user','content':[{'type':'image'},{'type':'text','text':PROMPT}]}]
        self.prompt = self.proc.apply_chat_template(msg,tokenize=False,add_generation_prompt=True)
        q = BitsAndBytesConfig(load_in_4bit=True,bnb_4bit_compute_dtype=torch.float16,
            bnb_4bit_quant_type='nf4',bnb_4bit_use_double_quant=True)
        base = Qwen2_5_VLForConditionalGeneration.from_pretrained(root/'base',local_files_only=True,
            device_map={'':0},dtype=torch.float16,quantization_config=q,attn_implementation='sdpa')
        self.model = PeftModel.from_pretrained(base,str(adapter),is_trainable=True,local_files_only=True)
        self.model.eval()
        self.verify(adapter)
        self.params = {}
        for name,param in self.model.named_parameters():
            use = ('.lora_' in name and 'language_model.layers.' in name and
                   any(f'.layers.{n}.' in name for n in range(32,36)))
            param.requires_grad_(use)
            if use:
                self.params[name] = param
        if len(self.params)!=56:
            raise RuntimeError('Unexpected adapter layout')

    def verify(self, folder):
        weights = dict(self.model.named_parameters())
        with safe_open(folder/'adapter_model.safetensors',framework='pt',device='cpu') as f:
            if len(f.keys())!=696:
                raise RuntimeError('Incomplete adapter')
            for key in f.keys():
                v = weights[key.removesuffix('.weight')+'.default.weight']
                if not torch.equal(v.detach().cpu(),f.get_tensor(key).to(v.dtype)):
                    raise RuntimeError('Adapter mismatch')
        print('verified',folder,flush=True)

    def batch(self, directory, rows):
        images = []
        for row in rows:
            with Image.open(directory/row['file']) as im:
                images.append(im.convert('RGB'))
        data = self.proc(text=[self.prompt]*len(rows),images=images,
                         padding=True,return_tensors='pt').to('cuda:0')
        return self.model(**data,use_cache=False,logits_to_keep=1).logits[:,-1,self.ids].float()


if __name__=='__main__':
    root, lab, dest = map(Path,sys.argv[1:4])
    dest.mkdir(exist_ok=False)
    engine = Engine(root,lab/'pilot2/candidate')
    from wall_strip_experiment import train
    train(engine,lab,dest)