"""Local configuration and encrypted credentials for the current Windows user."""
import base64
import contextlib
import copy
import ctypes
import json
import os
import re
import sqlite3
import threading
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

from engine_policy import CARDS, MODES
from engine_providers import endpoint

APP = Path(__file__).resolve().parent
FEATURES = dict(voice=False, image_read=True, image_send=True, sticker_read=True, sticker_send=False,
                reaction=False, poke=False, netease=False, qqmusic=False, bili=False, checkin=False)
PROFILE = dict(mode="quiet", provider="membership", model="", effort="default", card="longniang",
               activity=100, daily=100, enabled=False, memory=True, notes="", instructions="", name="", features=FEATURES)
CONFIG = dict(admin="", bot="", http="http://127.0.0.1:3000", ws="ws://127.0.0.1:3001",
              api_base="https://api.openai.com/v1", api_protocol="auto", local_base="", local_protocol="auto",
              relay_model="", relay_effort="default", cache_dir="",daily=500, token_limit=0, delivery="admin_only")
LOCK = threading.RLock()
ACCOUNT = re.compile(r"[1-9][0-9]{3,15}")

def protect(value, decrypt=False):
    class Blob(ctypes.Structure):
        _fields_ = [('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_char))]
    raw = base64.b64decode(value) if decrypt else value.encode()
    buf = ctypes.create_string_buffer(raw)
    src, dest = Blob(len(raw),ctypes.cast(buf,ctypes.POINTER(ctypes.c_char))), Blob()
    fn = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dest)):
        raise ValueError("Windows 无法处理本机凭据")
    try:
        output = ctypes.string_at(dest.data,dest.size)
        return output.decode() if decrypt else base64.b64encode(output).decode()
    finally:
        ctypes.windll.kernel32.LocalFree(dest.data)

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.db = sqlite3.connect(self.root/'小龙娘.sqlite3',check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS app (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS seen (k TEXT PRIMARY KEY, ts INTEGER)')
        self.db.commit()
        presets = json.loads((APP/'characters.json').read_text(encoding='utf-8'))
        if not self.db.execute('SELECT 1 FROM app').fetchone():
            config = CONFIG.copy()
            self.save(dict(config=config,secrets={},scopes={},people={},groups={},usage={},
                           cards={**{k:dict(name=n,summary=s,prompt=p) for k,n,s,p in CARDS}, **presets},
                           epoch=0,relay_thread="",marks={},stickers={},memory_schema=2))
        else:
            previous = self.read()
            if previous.get('memory_schema',1)<2 or presets.keys()-previous['cards'].keys():
                with self.edit() as s:
                    if s.get('memory_schema',1)<2:
                        s['keyword_history']={'groups':s['groups'],'people':s['people']}
                        s.update(groups={},people={},memory_schema=2)
                    for card, preset in presets.items():
                        s['cards'].setdefault(card,preset)

    def read(self):
        with LOCK:
            return json.loads(self.db.execute('SELECT data FROM app WHERE id=1').fetchone()[0])

    def save(self,state):
        with LOCK,self.db:
            self.db.execute('INSERT OR REPLACE INTO app VALUES (1,?)',(json.dumps(state,ensure_ascii=False),))

    @contextlib.contextmanager
    def edit(self):
        with LOCK:
            state=self.read()
            yield state
            self.save(state)

    def claim(self,key):
        with LOCK,self.db:
            self.db.execute("DELETE FROM seen WHERE ts < unixepoch()-172800")
            return self.db.execute("INSERT OR IGNORE INTO seen VALUES (?,unixepoch())",(key,)).rowcount==1

    def public(self):
        s=self.read()
        s['has_secret']={k:bool(v) for k,v in s.pop('secrets').items()}
        s.pop('relay_thread',None)
        s.pop('pending_topics',None)
        return s

def configure(store, data):
    with store.edit() as s:
        c=s['config']
        old_ids=(c['admin'],c['bot'])
        previous_addresses={k:c[k] for k in ('http','ws')}
        old_base=c['api_base']
        old_local=c['local_base']
        for k in CONFIG:
            if k not in data: continue
            v=data[k]
            if k in ('admin','bot') and (v or c[k]) and not ACCOUNT.fullmatch(str(v)): raise ValueError("请填写有效的 QQ 号")
            if k in ('http','ws'):
                p=urlsplit(str(v))
                if p.scheme!=('http' if k=='http' else 'ws') or p.hostname not in ('127.0.0.1','localhost','::1') or p.username or p.password or p.fragment or p.query or (k=='http' and p.path not in ('','/')):
                    raise ValueError("QQ 适配器必须使用本机回环地址")
                _=p.port
            if k=='api_protocol' and v not in ('auto','openai','anthropic','responses') or k=='local_protocol' and v not in ('auto','ollama','openai'):raise ValueError('模型协议无效')
            if k in ('api_base','local_base') and (k!='local_base' or v): endpoint(v,'/chat' if k=='api_base' else '/api/chat',k=='local_base')
            if k=='cache_dir' and v:
                path=Path(v)
                if not path.is_absolute() or len(path.parts)<3 or str(path).startswith('\\\\') or not path.is_dir():
                    raise ValueError('请指定适配器的本地附件缓存子目录')
            if k=='delivery' and v not in ('off','admin_only','live'): raise ValueError("发送策略无效")
            if k=='delivery' and v=='live' and c[k]!='live' and data.get('confirm')!='开启已选会话': raise ValueError("请确认对已启用会话开放发送")
            if k in ('daily','token_limit'): v=max(0,min(int(v),10**9))
            c[k]=v if isinstance(v,int) else str(v).strip()[:512]
        if c['bot'] and c['bot']==c['admin']: raise ValueError("机器人和管理员需要不同的 QQ 号")
        for address,credential in [('http','http_token'),('ws','ws_token')]:
            if address in data and previous_addresses[address]!=c[address]:
                s['secrets'].pop(credential,None)
        if old_local!=c['local_base']:s['secrets'].pop('local_key',None)
        if old_base!=c['api_base']: s['secrets'].pop('api_key',None)
        if any(a and a!=b for a,b in zip(old_ids,(c['admin'],c['bot']))):
            for field in ('scopes','people','groups','usage','marks','stickers','observations','directory','directory_times','keyword_history','pending_topics','memory_version','memory_notes','topic_counts'): s[field]={}
            c['delivery']='admin_only'
            s['relay_thread']=''
            s.pop('relay_space',None)
            s['relay_enabled']=False
        for key in ('http_token','ws_token','api_key','local_key'):
            if data.get(key): s['secrets'][key]=protect(str(data[key]))
        s['epoch']+=1

def scope_key(key):
    if not re.fullmatch(r'(private|group):[1-9][0-9]{3,15}',key): raise ValueError("会话格式无效")
    return key

def profile(s,key):
    p=copy.deepcopy(PROFILE)
    p['enabled']=key=='private:'+s['config']['admin']
    p.update(copy.deepcopy(s['scopes'].get(key,{})))
    p['features']={**FEATURES,**p['features']}
    p.setdefault('on_board',p['enabled'])
    return p

def set_scope(store,key,data):
    scope_key(key)
    with store.edit() as s:
        apply_scope(s,key,data)

def apply_scope(s,key,data):
    p=profile(s,key)
    for k in PROFILE:
        if k not in data: continue
        v=data[k]
        if k=='features':
            p[k].update({f:bool(v[f]) for f in FEATURES if f in v});continue
        if k=='mode' and v not in MODES or k=='provider' and v not in ('membership','api','local') or k=='card' and v not in s['cards']: raise ValueError("配置选项无效")
        if k in ('daily','activity'): v=max(0,min(int(v),10000 if k=='daily' else 200))
        elif k in ('enabled','memory'): v=bool(v)
        else: v=str(v).strip()[:1800 if k in ('notes','instructions') else 128]
        if k=='memory' and p[k]!=v:
            versions=s.setdefault('memory_version',{})
            versions[key]=versions.get(key,0)+1
        p[k]=v
    before=profile(s,key)
    if before['features']['image_read'] and not p['features']['image_read']:
        p['image_generation']=p.get('image_generation',0)+1
    if before['enabled'] and not p['enabled'] or before['mode']!=p['mode']:
        p['study_generation']=p.get('study_generation',0)+1
    s['scopes'][key]=p
