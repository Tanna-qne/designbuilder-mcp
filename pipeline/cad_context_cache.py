"""Read the original CADs once, retaining block membership for cross-window context."""
import hashlib
import json
from pathlib import Path
import sys

from cad_rescue import extract


def refresh(lab,archive,dest):
    rows = json.loads((lab/'pilot4/real/index.json').read_text('utf8'))
    dest.mkdir(exist_ok=True,parents=True)
    for name,digest in sorted({(r['drawing'],r['sha256']) for r in rows}):
        files = [lab/'raw'/name] if '.' in name else list(archive.glob(name+'.*'))
        if len(files)!=1 or hashlib.sha256(files[0].read_bytes()).hexdigest()!=digest:
            raise ValueError('Wrong or missing input '+name)
        out = dest/(name+'.json')
        if out.exists() and json.loads(out.read_text('utf8')).get('original_sha256')==digest:
            continue
        data = extract(files[0],allow_incomplete=True,trace_blocks=True)
        if len(data['lines'])!=len(data['line_owners']):
            raise ValueError('Line owner mismatch')
        data.update(original_sha256=digest)
        out.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),'utf8')
        print(name,len(data['lines']),len(data['instances']),data['incomplete'],flush=True)


if __name__=='__main__':
    refresh(*map(Path,sys.argv[1:]))