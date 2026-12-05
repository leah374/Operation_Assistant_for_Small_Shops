"""Local Chinese neural embeddings for the semantic retrieval lane."""
import hashlib
import os
from pathlib import Path
import site
import tempfile
from functools import lru_cache
from threading import Lock

from .db import ROOT

RUNTIME = ROOT / 'data' / 'knowledge_runtime'
MODEL_ID = 'BAAI/bge-small-zh-v1.5'
QUERY_PREFIX = '为这个句子生成表示以用于检索相关文章：'
MAX_TOKENS = 448
_LOCK = Lock()


class EmbeddingsUnavailable(RuntimeError):
    pass


class LocalEmbedding:
    def __init__(self):
        model, tokenizer = RUNTIME/'model.onnx', RUNTIME/'tokenizer.json'
        if not model.is_file() or not tokenizer.is_file():
            raise EmbeddingsUnavailable('missing_local_model')
        site.addsitedir(str(RUNTIME/'deps'))
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer

            self.np = np
            self.tokenizer = Tokenizer.from_file(str(tokenizer))
            self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
            self.tokenizer.enable_padding()
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(str(model), sess_options=options, providers=['CPUExecutionProvider'])
        except (ImportError, OSError, ValueError, RuntimeError) as error:
            raise EmbeddingsUnavailable('invalid_local_model') from error
        self.names = {value.name for value in self.session.get_inputs()}
        model_hash=hashlib.sha256()
        with model.open('rb') as handle:
            for block in iter(lambda: handle.read(1024*1024), b''):
                model_hash.update(block)
        tokenizer_sha=hashlib.sha256(tokenizer.read_bytes()).hexdigest()
        self.version=f'{MODEL_ID}:{model_hash.hexdigest()}:{tokenizer_sha}:cls:{MAX_TOKENS}'

    def encode(self, texts):
        batches=[]
        for start in range(0,len(texts),8):
            items=self.tokenizer.encode_batch(list(texts[start:start+8]))
            inputs = {'input_ids':[item.ids for item in items],
                      'attention_mask':[item.attention_mask for item in items],
                      'token_type_ids':[item.type_ids for item in items]}
            encoded=self.session.run(None,{key:self.np.asarray(inputs[key],dtype=self.np.int64)
                                           for key in self.names})[0]
            cls=encoded[:,0,:] if encoded.ndim==3 else encoded
            batches.append(cls / self.np.maximum(self.np.linalg.norm(cls,axis=1,keepdims=True),1e-12))
        return self.np.concatenate(batches,axis=0)


@lru_cache(maxsize=1)
def embedding():
    return LocalEmbedding()


@lru_cache(maxsize=2)
def _document_index(model, texts):
    index_path=RUNTIME/'document_vectors.npz'
    unique=hashlib.sha256((model.version+'\0'+'\0'.join(texts)).encode()).hexdigest()
    try:
        with model.np.load(index_path,allow_pickle=False) as data:
            if data['version'].item()==unique and len(data['vectors'])==len(texts):
                return data['vectors']
    except (OSError,ValueError,KeyError):
        pass
    vectors=model.encode(texts)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=RUNTIME,delete=False) as target:
            tmp=Path(target.name)
            model.np.savez_compressed(target,version=unique,vectors=vectors)
        os.replace(tmp,index_path)
    except OSError:
        pass
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
    return vectors


def rank_similar(query, texts, indices, *, limit):
    if not texts or not indices:
        return []
    try:
        with _LOCK:
            model=embedding()
            table=_document_index(model,texts)
            query_vector=model.encode((QUERY_PREFIX+query,))[0]
        scores=table[list(indices)] @ query_vector
        matches=[(i,float(score)) for i,score in zip(indices,scores) if score>=.46]
        return sorted(matches,key=lambda item:(-item[1],item[0]))[:limit]
    except EmbeddingsUnavailable:
        raise
    except (OSError,ValueError,RuntimeError,KeyError,IndexError) as error:
        raise EmbeddingsUnavailable('embedding_inference_failed') from error
