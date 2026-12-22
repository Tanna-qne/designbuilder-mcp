"""Single-window NVRTC bridge for the pinned SymPoint CUDA kernels (inference only)."""
from functools import lru_cache
from pathlib import Path
import numpy as np
import torch
import cupy as cp

SOURCE = Path(__import__('modules').__file__).parent/'pointops/src'


@lru_cache(None)
def compile_kernel(which,size):
    # Retain upstream sampling and nearest-neighbour order, including distance ties.
    if which=='knn':
        src = (SOURCE/'knnquery/knnquery_cuda_kernel.cu').read_text('utf8')
        src = src[src.index('__device__'):src.index('void knnquery_cuda_launcher')]
        # Decoder interpolation requests up to 256 neighbours. Match scratch space to k.
        src = src.replace('[100]',f'[{size}]')
        name = 'knnquery_cuda_kernel'
    else:
        src = (SOURCE/'sampling/sampling_cuda_kernel.cu').read_text('utf8')
        src = src[src.index('__device__'):src.index('void furthestsampling_cuda_launcher')]
        src = src[:src.index('template <')]+src[src.index('__global__'):]
        src = src.replace('block_size',str(size))
        name = 'furthestsampling_cuda_kernel'
    return cp.RawKernel(src.replace('__global__ void','extern "C" __global__ void'),name)


def launch(kernel,grid,threads,args):
    with cp.cuda.ExternalStream(torch.cuda.current_stream().cuda_stream):
        packed = tuple(cp.from_dlpack(v) if torch.is_tensor(v) else np.int32(v) for v in args)
        kernel((grid,),(threads,),packed)


def knnquery_cuda(m,k,xyz,query,offset,new_offset,index,distance):
    k = int(k)
    if not (1<=k<=256 and offset.numel()==new_offset.numel()==1
            and xyz.dtype==query.dtype==torch.float32 and index.shape==(m,k)
            and len(query)==m and xyz.shape[1]==query.shape[1]==3):
        raise ValueError('Unsupported neighbour request')
    launch(compile_kernel('knn',k),(m+255)//256,256,
           (m,k,xyz,query,offset,new_offset,index,distance))


def furthestsampling_cuda(b,n,xyz,offset,new_offset,tmp,index):
    if b!=1 or xyz.dtype!=torch.float32 or xyz.shape[1]!=3 or len(index)>len(xyz):
        raise ValueError('Expected one point cloud')
    threads = min(1024,1<<(len(xyz).bit_length()-1))
    launch(compile_kernel('fps',threads),1,threads,(xyz,offset,new_offset,tmp,index))