"""Prepare a local, pinned SymPoint V2 inference tree from user-provided archives."""
from pathlib import Path
import hashlib
import sys
from zipfile import ZipFile

REV = '24594875d89a36c1a91da748c999588c8599fe9b'
WEIGHTS = '02b8898507f646fcf4779ec83f5514829d8845429f730bbdf3f60558bc3cc302'
FILES = {
    'modules/pointops/functions/pointops.py':'8a6651fb80931892',
    'modules/pointops/src/knnquery/knnquery_cuda_kernel.cu':'86759f1152fc0f14',
    'modules/pointops/src/sampling/sampling_cuda_kernel.cu':'2056408cd7fad30e',
    'modules/pointtransformer_utils.py':'23a7023b01fc3834',
    'svgnet/data/svg3.py':'0b8cf50a0a6cbd8f',
    'svgnet/model/basic_operators.py':'adf771c1986dfd9a',
    'svgnet/model/decoder.py':'646e851b171fc28e',
    'svgnet/model/dn_query.py':'5a952560fb86bb21',
    'svgnet/model/pointtransformer.py':'40cf60247fa64ece',
    'svgnet/model/position_embedding.py':'dd4304fd13d3205f',
    'svgnet/model/svgnet.py':'6bd8f8b0457af63d',
}


def prepare(downloads, dest):
    dest.mkdir(exist_ok=True,parents=True)
    with ZipFile(downloads/'spv2-rep.zip') as archive:
        payload = archive.read('spv2-rep/best.pth')
        if hashlib.sha256(payload).hexdigest()!=WEIGHTS:
            raise ValueError('Checkpoint mismatch')
        (dest/'best.pth').write_bytes(payload)
        (dest/'model.yaml').write_bytes(archive.read('spv2-rep/svg_pointT.yaml'))
    with ZipFile(downloads/'SymPointV2-master.zip') as archive:
        if archive.comment.decode()!=REV:
            raise ValueError('Unverified upstream revision')
        for name,digest in FILES.items():
            data = archive.read('SymPointV2-master/'+name)
            if not hashlib.sha256(data).hexdigest().startswith(digest):
                raise ValueError('Unexpected source file '+name)
            text = data.decode().replace('\r','')
            # Keep forward code. Bypass training imports and the original extension build.
            if name.endswith('/pointops.py'):
                text = text[:text.index('try:')]+'import sympoint_kernels as pointops_cuda\n'+text[text.index('class FurthestSampling'):]
            if name.endswith('/svgnet.py'):
                text = text.replace('from ..util import cuda_cast','def cuda_cast(fn): return fn')
            if name.endswith('/svg3.py'):
                text = text.replace('from .aug_utils import *','')
            target = dest/'runtime'/name
            target.parent.mkdir(exist_ok=True,parents=True)
            target.write_text(text,'utf8')
            if name.endswith('.py'):
                for parent in target.parents:
                    if parent==dest/'runtime':
                        break
                    (parent/'__init__.py').touch(exist_ok=True)


if __name__=='__main__':
    prepare(*map(Path,sys.argv[1:]))