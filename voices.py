"""Per-character prerecorded QQ voice clips."""
import base64
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from codex_relay import secure_path
from engine_policy import clean
from state import APP,LOCK

MAX_BYTES=6*1024*1024
FORMATS={'.mp3','.wav','.ogg','.amr','.silk'}
def folder(store,card):
    if not isinstance(card,str) or not re.fullmatch('[a-z0-9_-]{1,64}',card) or card not in store.read()['cards']:raise ValueError('人物卡不存在')
    path=secure_path(store.root/'voices'/card,store.root)
    if not path.exists():
        path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as root:
            staged=Path(root)/card
            staged.mkdir()
            if card in ('dayu','longniang'):
                for clip in (APP/'voice_defaults'/card).glob('*.wav'):
                    shutil.copyfile(clip,staged/clip.name)
            staged.rename(path)
    return path

def library(store,card):
    with LOCK:
        directory=folder(store,card)
        return {hashlib.sha256(p.name.encode()).hexdigest()[:12]:p for p in sorted(directory.iterdir())
                if p.suffix.lower() in FORMATS and p.is_file() and not p.is_symlink() and p.stat().st_nlink==1 and 0<p.stat().st_size<=MAX_BYTES}

def import_clip(store,card,name,encoded):
    if not isinstance(name,str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,120}',name) or name.split('.')[0].upper() in {'CON','NUL','AUX','PRN',*(f'COM{i}' for i in range(10)),*(f'LPT{i}' for i in range(10))}:raise ValueError('语音文件名无效')
    data=base64.b64decode(encoded,validate=True)
    ext=Path(name).suffix.lower()
    valid={'.wav':data.startswith(b'RIFF') and data[8:12]==b'WAVE','.ogg':data.startswith(b'OggS'),'.mp3':data.startswith(b'ID3') or len(data)>1 and data[0]==255 and data[1]&224==224,'.amr':data.startswith(b'#!AMR'),'.silk':data.lstrip(b'\x02').startswith(b'#!SILK')}
    if not valid.get(ext) or not 12<=len(data)<=MAX_BYTES:raise ValueError('请选择有效的 MP3、WAV、OGG、AMR 或 SILK，每条不超过 6 MiB')
    with LOCK:
        directory=folder(store,card);dest=secure_path(directory/name,store.root)
        if not dest.exists() and len(library(store,card))>=128:raise ValueError('每张卡最多 128 条语音')
        fd,tmp=tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd,'wb') as f:f.write(data)
            os.replace(tmp,dest)
        finally:Path(tmp).unlink(missing_ok=True)
