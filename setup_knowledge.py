"""Install the local CPU embedding runtime for the demo knowledge library."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import Request, urlopen

RUNTIME = Path(__file__).resolve().parent / 'data' / 'knowledge_runtime'
MODEL_PATH = '/Xenova/bge-small-zh-v1.5/resolve/75c43b0/'
ASSETS = {
    'tokenizer.json': ('tokenizer.json','48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26'),
    'model.onnx': ('onnx/model_quantized.onnx','15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc'),
}


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(use_mirror=False):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    root=('https://hf-mirror.com' if use_mirror else 'https://huggingface.co')+MODEL_PATH
    for filename, (remote, expected_hash) in ASSETS.items():
        target = RUNTIME / filename
        if target.exists() and checksum(target)==expected_hash:
            continue
        temp = target.with_suffix(target.suffix + '.part')
        try:
            req = Request(root + remote, headers={'User-Agent':'TeaShopKnowledgeSetup/1.0'})
            with urlopen(req, timeout=35) as response, temp.open('wb') as out:
                shutil.copyfileobj(response, out)
            if checksum(temp)!=expected_hash:
                raise ValueError('Model checksum mismatch: ' + filename)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skip-deps', action='store_true', help='download model and tokenizer files only')
    parser.add_argument('--mirror', action='store_true', help='use the mirror with the same pinned checksums')
    args = parser.parse_args()
    download(args.mirror)
    if not args.skip_deps:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--target', str(RUNTIME/'deps'),
                        'onnxruntime>=1.20,<2', 'tokenizers>=0.21,<1'], check=True)
    print('Local BGE model and tokenizer ready.')
