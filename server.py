"""小龙娘 desktop entry point. Only loopback HTTP can reach the control panel."""
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
from runtime import Runtime, get_bridge
from state import APP, FEATURES, LOCK, PROFILE, Store, apply_scope, configure, profile, protect, scope_key, set_scope
from codex_relay import BridgeError
from engine_providers import ProviderError

HOST='127.0.0.1'
PORT=18373
ROOT=APP/'本机数据'
FILES={'/dragon.png':'dragon.png','/':'index.html','/style.css':'style.css','/app.js':'app.js','/reasoning.js':'reasoning.js','/contacts.js':'contacts.js','/board.js':'board.js','/connections.js':'connections.js'}

def open_panel(port,token):
    url=f'http://{HOST}:{port}/#'+token
    for base in ('ProgramFiles(x86)','ProgramFiles','LOCALAPPDATA'):
        edge=Path(os.environ.get(base,''))/'Microsoft/Edge/Application/msedge.exe'
        if edge.is_file():
            subprocess.Popen([str(edge),'--new-window',url],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));return
    os.startfile(url)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def output(self,status,data,mime='application/json; charset=utf-8'):
        if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        for key,val in {'Content-Type':mime,'Content-Length':str(len(data)),'Cache-Control':'no-store',
                        'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
                        'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://p.qlogo.cn https://q1.qlogo.cn; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"}.items():
            self.send_header(key,val)
        self.end_headers(); self.wfile.write(data)
    def access(self,api=False):
        expected=f'{HOST}:{self.server.server_port}'
        if self.headers.get('Host')!=expected or self.headers.get('Origin') not in (None,'http://'+expected):
            self.output(403,{'error':'来源无效'});return False
        if api and not hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+self.server.token).encode()):
            self.output(403,{'error':'请双击项目目录中的启动脚本重新打开控制台'});return False
        return True
    def do_GET(self):
        if not self.access(self.path.startswith('/api/')): return
        if self.path in FILES:
            name=FILES[self.path]
            return self.output(200,(APP/'web'/name).read_bytes(),{'png':'image/png','html':'text/html','js':'text/javascript','css':'text/css'}[name.split('.')[-1]]+'; charset=utf-8')
        if self.path=='/health': return self.output(200,{'service':'小龙娘'})
        if self.path.startswith('/instance/') and len(self.path)==42:
            return self.output(200,{'proof':hmac.digest(self.server.token.encode(),self.path.encode(),'sha256').hex()})
        if self.path=='/api/state':
            state=self.server.store.public()
            state.update(status=self.server.bot.status,log=list(self.server.bot.log),defaults=PROFILE,catalog=self.server.bot.catalog)
            return self.output(200,state)
        self.output(404,{})
    def do_POST(self):
        if not self.access(True): return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=(8500000 if self.path=='/api/voice-import' else 100000) or self.headers.get_content_type()!='application/json': raise ValueError("请求格式无效")
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict): raise ValueError('请求格式无效')
            store=self.server.store
            if self.path=='/api/config':
                configure(store,data)
                self.server.bot.close_session()
                self.server.bot.relay=None
                self.server.bot.history.clear()
                self.server.bot.status='正在检查 QQ 连接'
            elif self.path=='/api/identify-qq':
                from engine_providers import endpoint,json_http
                from state import ACCOUNT
                from urllib.parse import urlsplit
                st=store.read();base=str(data.get('http','')).strip()
                if urlsplit(base).path not in ('','/') or urlsplit(base).scheme!='http':raise ValueError('请填写本机 OneBot HTTP 基础地址')
                url=endpoint(base,'/get_login_info',True)
                key=str(data.get('http_token','')).strip()
                if not key and base==st['config']['http'] and st['secrets'].get('http_token'):key=protect(st['secrets']['http_token'],True)
                if not key:raise ValueError('请先填写本机 QQ 适配器的 HTTP 令牌')
                r=json_http(url,{},key,timeout=5)
                account=str((r.get('data') or {}).get('user_id',''))
                if r.get('retcode')!=0 or not ACCOUNT.fullmatch(account):raise ValueError('本机适配器未返回已登录的 QQ 号')
                return self.output(200,{'bot':account})
            elif self.path=='/api/member-status':
                from codex_relay import membership_status
                ok,message=membership_status()
                return self.output(200,{'ok':ok,'message':message})
            elif self.path in ('/api/models','/api/probe-model'):
                from engine_providers import api_protocol,discover_local,generate,list_models
                st=store.read();c=dict(st['config'])
                provider=data.get('provider')
                if provider not in ('api','local'):raise ValueError('请选择 API 或本地连接')
                addr=provider+'_base';protocol=provider+'_protocol';secret=provider+'_key'
                c[addr]=str(data.get(addr,c[addr])).strip()
                c[protocol]=str(data.get(protocol,c.get(protocol,'auto')))
                allowed_protocols=('auto','openai','anthropic','responses') if provider=='api' else ('auto','openai','ollama')
                if c[protocol] not in allowed_protocols:raise ValueError('协议无效')
                key=str(data.get(secret,'')).strip()
                if not key and c[addr]==st['config'][addr] and st['secrets'].get(secret):
                    key=protect(st['secrets'][secret],True)
                c.update(provider=provider);c[secret]=key
                if self.path=='/api/probe-model':
                    req=dict(model=str(data.get('model','')).strip(),system='Reply with OK.',user='Connection test.',images=[],effort='default',max_output_tokens=128)
                    result=generate(c,req,None)
                    if not result.get('text'):raise ProviderError('模型没有返回可用的文本')
                    return self.output(200,{'message':'基础连接成功：模型返回了文本。群聊、视觉和文件回传需另行验证。'})
                if provider=='local':
                    return self.output(200,{'services':discover_local(c,key)})
                return self.output(200,{'models':list_models(c[addr],api_protocol(c),key)})
            elif self.path=='/api/scope': set_scope(store,data['key'],data)
            elif self.path in ('/api/board','/api/conversation'):
                key=scope_key(data['key'])
                with LOCK:
                    reset=False
                    with store.edit() as st:
                        p=profile(st,key)
                        admin=key=='private:'+st['config']['admin']
                        if self.path=='/api/board':
                            p['on_board']=bool(data['selected'])
                            if not p['on_board']:
                                if p['enabled']:p['study_generation']=p.get('study_generation',0)+1
                                p['enabled']=False
                                if admin:st['relay_enabled']=False;reset=True
                            st['scopes'][key]=p
                        else:
                            if not p['on_board']:raise ValueError('请先将这个会话勾选到对话卡')
                            patch=dict(data.get('patch',{}))
                            relay_mode=patch.get('mode')=='codex'
                            if relay_mode or 'relay_model' in patch or 'relay_effort' in patch:
                                if not admin:raise ValueError('第四模式仅限管理员私聊')
                            if relay_mode:
                                if not st.get('relay_enabled') and data.get('confirm')!='开启 Codex 私聊':raise ValueError('请先确认本机 Codex 风险')
                                patch.pop('mode')
                            if admin and ('mode' in patch or relay_mode or patch.get('enabled') is False):
                                active=relay_mode and bool(patch.get('enabled',p['enabled']))
                                if relay_mode and not active:raise ValueError('请先启用此私聊')
                                reset=active!=bool(st.get('relay_enabled'))
                                st['relay_enabled']=active
                            for field in ('relay_model','relay_effort'):
                                if field in patch:
                                    value=str(patch.pop(field)).strip()[:128]
                                    reset=reset or value!=st['config'][field]
                                    st['config'][field]=value
                            apply_scope(st,key,patch)
                    if reset:
                        self.server.bot.close_session()
                        self.server.bot.relay=None
            elif self.path=='/api/batch':
                selected={scope_key(k) for k in data.get('keys',[])}
                with store.edit() as s:
                    for k,p in s['scopes'].items():
                        if k.startswith('group:') and (data.get('off') is True or k in selected):
                            apply_scope(s,k,{'enabled':not data.get('off')})
            elif self.path in ('/api/voice-list','/api/voice-import'):
                from voices import library,import_clip
                if self.path.endswith('import'):import_clip(store,data['card'],data['name'],data['audio'])
                return self.output(200,{'files':[p.name for p in library(store,data['card']).values()]})
            elif self.path=='/api/card':
                name=str(data['name']).strip()[:60]; prompt=str(data.get('prompt') or data.get('description') or '').strip()[:3800]
                if not name or not prompt: raise ValueError('人物卡需要名字和性格描述')
                with store.edit() as s: s['cards'][uuid.uuid4().hex]={'name':name,'summary':str(data.get('summary',''))[:200],'prompt':prompt}
            elif self.path=='/api/check':
                s=store.read()
                if not s['secrets'].get('http_token'): raise ValueError('请先保存 HTTP 令牌')
                return self.output(200,{'message':'已核验机器人账号 '+get_bridge(s).identity()})
            elif self.path=='/api/quota':
                from quota import read_quota
                return self.output(200,read_quota(store))
            elif self.path=='/api/stop':
                with LOCK:self.server.bot.stopping=True
                self.server.bot.close_session()
                threading.Thread(target=self.server.shutdown,daemon=True).start()
                return self.output(200,{'ok':True})
            elif self.path in ('/api/groups','/api/directory'):
                self.server.bot.sync_directory(('group',) if self.path=='/api/groups' else ('group','private'))
            elif self.path=='/api/forget':
                k=scope_key(data['key'])
                with store.edit() as s:
                    if k.startswith('group:'): s['groups'].pop(k,None)
                    else: s['people'].pop(k.split(':')[1],None)
                    if k in s['scopes']: s['scopes'][k]['notes']=''
                    s.get('observations',{}).pop(k,None)
                    group=k.startswith('group:')
                    s.get('keyword_history',{}).get('groups' if group else 'people',{}).pop(k if group else k.split(':')[1],None)
                    s.get('pending_topics',{}).pop(k,None)
                    s.get('memory_notes',{}).pop(k,None)
                    s.get('topic_counts',{}).pop(k,None)
                    versions=s.setdefault('memory_version',{})
                    versions[k]=versions.get(k,0)+1
                    for study in (True,False):self.server.bot.history.pop((s['epoch'],k,study),None)
                    for ref in list(self.server.bot.study_threads):
                        if ref[1]==k:self.server.bot.study_threads.pop(ref,None)
            else: return self.output(404,{})
            self.output(200,{'ok':True})
        except (BridgeError,ProviderError,ValueError,KeyError,TypeError) as ex:
            self.output(400,{'error':str(ex) if isinstance(ex,(BridgeError,ProviderError,ValueError)) else '配置字段无效'})
        except Exception: self.output(500,{'error':'本机操作失败，请检查目录权限'})

class LocalPanelServer(ThreadingHTTPServer):
    allow_reuse_address=False
    allow_reuse_port=False

    def server_bind(self):
        if os.name=='nt':
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

def existing_panel_token():
    opener=build_opener(ProxyHandler({}))
    challenge='/instance/'+secrets.token_hex(16)
    deadline=time.monotonic()+18
    while True:
        try:
            token=protect((ROOT/'panel.key').read_text(),True)
            with opener.open(f'http://{HOST}:{PORT}'+challenge,timeout=2) as res:
                proof=json.load(res).get('proof','')
            if hmac.compare_digest(proof,hmac.digest(token.encode(),challenge.encode(),'sha256').hex()):
                return token
        except (OSError,ValueError):
            pass
        if time.monotonic()>=deadline:raise RuntimeError('未能核验现有控制台')
        time.sleep(.25)

def main():
    visible='--headless' not in sys.argv
    try: service=LocalPanelServer((HOST,PORT),Handler)
    except OSError:
        token=existing_panel_token()
        if visible: open_panel(PORT,token)
        return
    service.token=secrets.token_urlsafe(40)
    service.store=Store(ROOT)
    token_file=ROOT/'panel.key.tmp'
    token_file.write_text(protect(service.token),encoding='ascii')
    token_file.replace(ROOT/'panel.key')
    service.bot=Runtime(service.store)
    service.bot.start()
    if visible: threading.Timer(.3,open_panel,args=(PORT,service.token)).start()
    service.serve_forever()

if __name__=='__main__':
    try: main()
    except Exception as exc:
        if '--headless' in sys.argv: raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,'请检查端口 18373 是否可用，以及本机数据目录是否可写。错误类型 '+type(exc).__name__,'小龙娘 启动失败',16)
