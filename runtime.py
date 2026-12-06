"""QQ event handling. The transport owns authenticated identities and recipient checks."""
import collections
import concurrent.futures
import datetime
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from bridge import OneBot, normalize_event
from codex_relay import BridgeError, CodexRelay, codex_executable, membership, secure_path
from engine_policy import MEMORY_PROMPT, MODES, SENSITIVE, clean, proposed_note, proposed_topic, recall_notes, usable_memory_source, system_prompt
from engine_providers import ProviderError, generate, valid_images
from codex_session import Conversation
from math_layout import MATH_PROMPT,Typeset
from state import ACCOUNT, APP, LOCK, profile, protect, set_scope

import websocket

def sticker_library(state,key):
    """Index by image digest; group conversations share images, private chats remain separate."""
    library={}
    for owner,entries in state['stickers'].items():
        if owner!=key and not (key.startswith('group:') and (owner=='shared' or re.fullmatch(r'group:\d+',owner))):continue
        for digest,caption in entries.items():
            if re.fullmatch('[0-9a-f]{64}',digest):
                library.setdefault(digest,(owner,caption))
    return library

def addressed_name(text,names):
    text=text.strip()
    for name in sorted(filter(None,names),key=len,reverse=True):
        # A vocative at either end; a third-person report is not a call.
        if text.startswith(name) and re.match(r'(?:说过|说她|说他|说自己|说要|说[“「]|刚(?:才|刚)|发了|讲过)',text[len(name):]):
            continue
        if re.match(re.escape(name)+r'(?:$|[，,、：:！!？?\s]|在吗|在不在|出来|你好|你|请|帮|能|可以|来|给|发|说|讲|陪|觉得|怎么看|再)',text):
            return True
        if re.search(r'[,，、\s]'+re.escape(name)+r'[!！?？。\s]*$',text):
            return True
    return False


def voice_sample_request(text,names):
    """An invitation to play a clip. Requests to dictate arbitrary text use chat."""
    line=text.strip()
    for name in sorted(filter(None,names),key=len,reverse=True):
        if line.startswith(name):
            line=line[len(name):].lstrip('，,：:、 ')
            break
    if not re.search(r'发|来|录|听|能|可以|用',line):return False
    return bool(re.fullmatch(
        r'(?:你|请你|请|麻烦你?|要不)?(?:能不能|可不可以|可以|能|能否|想听听?你?|我想听听?你?)?'
        r'(?:再)?(?:给我|帮我)?(?:再)?(?:用)?(?:发(?:送)?|来|录)?(?:一[条段个句]|[个条段句])?'
        r'(?:你的?|条)?(?:语音|声音)(?:消息)?(?:给我)?(?:听听|听一下|听|试试|看看)?'
        r'(?:可以吗|行吗|好不好|好嘛|吗|吧|呗|呀|啊|嘛)?[。！？!?~～\s]*',line))


def direct_quiet_request(text):
    command=unicodedata.normalize('NFKC',text).strip()
    return re.fullmatch(
        r'(?:(?:小龙娘|机器人)[,，、\s]*)?(?:麻烦(?:你)?|请(?:你)?)?\s*'
        r'(?:安静一会儿?|别刷屏|别插话|机器人好烦)(?:吧|啦|哦)?[。.!！\s]*',command) is not None


def study_condition(text, task):
    """Accept an actual constraint for a live task, independently of its introduction."""
    if not task:
        return False
    clause=re.sub(r'^(?:补充(?:一下)?(?:条件)?|条件|假设|设定|假定)(?:是|为)?[\s:：,，]*','',text.strip())
    clause=clause.rstrip('。.!！ ').strip()
    value=r'[-+]?(?:\d+(?:\.\d+)?(?:\s*[a-zA-Z°℃%²³/]+)?|[零一二三四五六七八九十百千万]+|正数|负数)'
    if re.fullmatch(r'(?:忽略|不计|不考虑|计入|考虑)(?:空气阻力|空气摩擦|摩擦力?|重力|阻力|浮力|误差|热损耗|损耗|边界效应)(?:的影响)?',clause):
        return True
    if re.fullmatch(r'(?:平面|斜面|表面|物体)?(?:光滑|无摩擦|绝热|匀速|静止)(?:平面|斜面|释放|状态|运动)?',clause):
        return True
    assignment=re.fullmatch(r'([a-zA-Z]|[\u4e00-\u9fff]{1,10})\s*(?:取值为|等于|大于|小于|至少|至多|为|取|是|[=<>≤≥])\s*('+value+r')',clause)
    if not assignment:
        return False
    name=assignment[1]
    return (len(name)==1 and name.isascii() or name in task['original'] or
            name in {'质量','初速度','末速度','速度','加速度','温度','压强','长度','面积','半径','角度','电流','电压','电阻','浓度','系数','时间','距离'})


def study_photos(previous, current, previous_label):
    """Take one distinct image from each source before filling the second slot."""
    selected=[]
    seen=set()
    def add(image,label):
        keys={(field,image[field]) for field in ('id','url') if image.get(field)}
        if not keys:
            keys={('segment',image['message_id'],image['index'])}
        if keys & seen:
            seen.update(keys)
            return
        seen.update(keys)
        selected.append({**image,'source_label':label})
    if previous:
        add(previous[0],previous_label)
    for image in current:
        if len(selected)==2:break
        add(image,'本次附图')
    for image in previous[1:]:
        if len(selected)==2:break
        add(image,previous_label)
    return selected


def today(): return datetime.date.today().isoformat()

def is_mode_command(text):
    return text.strip() == "/mode"

def guard_credentials(s, *values):
    """Keep configured credentials out of chat content and external searches."""
    def strings(obj):
        if isinstance(obj,str):yield obj
        elif isinstance(obj,dict):
            for k,v in obj.items():
                yield from strings(k)
                yield from strings(v)
        elif isinstance(obj,(list,tuple)):
            for item in obj:yield from strings(item)
    fields=tuple(strings(values))
    for sealed in s['secrets'].values():
        if sealed:
            secret=protect(sealed,True)
            if secret and any(secret in value for value in fields):
                raise BridgeError('已拦截含本机凭据的内容')

def get_bridge(s):
    c=s['config']
    return OneBot(c['http'],protect(s['secrets']['http_token'],True),c['bot'],c['admin'],c['delivery'],c.get('cache_dir'))

def get_catalog():
    try:
        proc=subprocess.run([codex_executable(),'debug','models','--bundled'],capture_output=True,encoding='utf-8',timeout=12,creationflags=subprocess.CREATE_NO_WINDOW)
        return {m['slug']:[i['effort'] for i in m['supported_reasoning_levels']] for m in json.loads(proc.stdout)['models'] if m.get('visibility')=='list'}
    except (ValueError,OSError,KeyError,BridgeError,subprocess.TimeoutExpired): return {}

def answer_image(folder,text):
    layout=Typeset(text)
    if layout.invalid:raise BridgeError('题解包含当前排版器不支持的公式')
    if layout.has_math:return layout.image(folder)
    from PIL import Image,ImageDraw,ImageFont
    fonts=Path(os.environ['WINDIR'])/'Fonts'
    font=ImageFont.truetype(str(next(f for f in [fonts/'msyh.ttc',fonts/'simhei.ttf',fonts/'simsun.ttc',fonts/'segoeui.ttf'] if f.exists())),28)
    lines=[]
    for para in text.splitlines():
        line='';width=0
        for char in para:
            advance=font.getlength(char)
            if width+advance>916 and line: lines.append(line);line='';width=0
            line+=char;width+=advance
        lines.append(line)
    if len(lines)>250: raise BridgeError("题解过长，改用文字发送")
    canvas=Image.new('RGB',(1024,148+45*len(lines)),'white');draw=ImageDraw.Draw(canvas)
    for x in range(1024):
        t=x/1023;draw.line((x,0,x,11),fill=(int(99+131*t),int(132+26*t),int(224-15*t)))
    draw.text((50,33),'小龙娘   /   STUDY',font=font,fill='#5b6591')
    for i,line in enumerate(lines): draw.text((50,97+45*i),line,font=font,fill='#20284d')
    dest=folder/'题解.png';canvas.save(dest)
    return dest

def send_answer(send,text,allow_images,solution=False,codex=False,plain_reply=''):
    layout=Typeset(text)
    text_method='send_codex_text' if codex else 'send_text'
    if not layout.has_math and not solution:
        send(text_method,text);return
    if allow_images and not layout.invalid:
        try:
            with tempfile.TemporaryDirectory() as td:
                image=layout.image(Path(td)) if layout.has_math else answer_image(Path(td),text)
                send('send_file',image,True)
            return
        except (BridgeError,OSError):pass
    readable=plain_reply if layout.invalid and plain_reply and not Typeset(plain_reply).has_math else layout.readable
    send(text_method,readable)
    if layout.invalid and readable==layout.readable:
        with tempfile.TemporaryDirectory() as td:
            original=Path(td)/'完整题解原文.txt';original.write_bytes(text.encode('utf-8'))
            send('send_file',original)

class InferenceSkipped(Exception):
    """The conversation changed or no dispatch slot remains."""

class Runtime:
    def __init__(self,store):
        self.store=store
        self.catalog=get_catalog()
        self.status='等待配置 QQ 连接'
        self.log=collections.deque(maxlen=48)
        self.stopping=False
        self.study_threads=collections.OrderedDict()
        self.history={}
        self.challenges={}
        self.relay=None
        self.session=None
        self.session_epoch=None
        self.admin_pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='xiaolongniang-admin')
        self.menu_pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='xiaolongniang-menu')
        self.menu={}
        self.last={}
        self.until={}
        self.sent_turns=collections.deque(maxlen=384)
        self.social_last={}
        self.mood={}
        self.pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='xiaolongniang')
        self.slots=threading.BoundedSemaphore(24)
        self.directory_lock=threading.Lock()

    def record(self,message):
        try:guard_credentials(self.store.read(),message)
        except (BridgeError,ValueError):message='隐私保护已隐藏此条诊断信息'
        self.log.appendleft(time.strftime('%H:%M:%S')+'  '+clean(message,500))

    def start(self):
        for fn in (self.receive,self.scheduler,self.watch_directory):
            threading.Thread(target=fn,daemon=True).start()

    def sync_directory(self, kinds=('group','private')):
        with self.directory_lock:
            s=self.store.read()
            bridge=get_bridge(s)
            bridge.identity()
            errors=[]
            for kind in kinds:
                group=kind=='group'
                try:
                    rows=bridge._call('get_group_list' if group else 'get_friend_list',{})
                    if not isinstance(rows,list):raise BridgeError('通讯录返回格式无效')
                    contacts={}
                    for row in rows:
                        ident=str(row.get('group_id' if group else 'user_id',''))
                        if ACCOUNT.fullmatch(ident) and (group or ident!=s['config']['bot']):
                            name=row.get('group_name') if group else row.get('remark') or row.get('nickname')
                            contacts[kind+':'+ident]=str(name or '')[:100]
                    with self.store.edit() as st:
                        if s['epoch']!=st['epoch']:raise BridgeError('连接配置已变化，请重新同步')
                        st.setdefault('directory',{})[kind]=contacts
                        st.setdefault('directory_times',{})[kind]=int(time.time())
                        if group:
                            for key,name in contacts.items():
                                if key not in st['scopes']:
                                    p=profile(st,key);p['name']=name;st['scopes'][key]=p
                except BridgeError as ex:
                    errors.append(str(ex))
            if errors:raise BridgeError(' / '.join(errors))

    def watch_directory(self):
        while not self.stopping:
            if self.status=='QQ 已连接':
                times=self.store.read().get('directory_times',{})
                kinds=[k for k in ('group','private') if time.time()-times.get(k,0)>900]
                if kinds:
                    try:self.sync_directory(kinds)
                    except (BridgeError,ValueError,OSError) as ex:self.record(str(ex))
                time.sleep(30)
            else:time.sleep(2)

    def receive(self):
        while not self.stopping:
            s=self.store.read(); c=s['config']; conn=None
            if not all([c['admin'],c['bot'],s['secrets'].get('ws_token'),s['secrets'].get('http_token')]):
                self.status='等待填写 QQ 连接';time.sleep(2);continue
            try:
                bridge=get_bridge(s); bridge.identity()
                conn=websocket.create_connection(c['ws'],header={'Authorization':'Bearer '+protect(s['secrets']['ws_token'],True)},timeout=4,redirect_limit=0,skip_utf8_validation=True,http_no_proxy=['localhost','127.0.0.1','::1'])
                if conn.getstatus()!=101: raise BridgeError("QQ 事件连接被拒绝")
                self.status='QQ 已连接'
                while not self.stopping:
                    try: raw=conn.recv()
                    except websocket.WebSocketTimeoutException:
                        if s['epoch']!=self.store.read()['epoch']:break
                        continue
                    if not raw: break
                    current=self.store.read()
                    if current['epoch']!=s['epoch']:break
                    if len(raw)>2_000_000: continue
                    ev=normalize_event(json.loads(raw),c['bot'])
                    if not ev or not self.allowed(current,ev): continue
                    if ev['scope']=='private' and ev['user_id']==c['admin']:
                        self.admin_pool.submit(self.dispatch,ev,s['epoch'],False)
                    elif ev['scope']=='group' and ev['user_id']==c['admin'] and ((ev['mentioned'] and is_mode_command(ev['text'])) or ev['text'].strip() in ('1','2','3','4')):
                        self.menu_pool.submit(self.dispatch,ev,s['epoch'],False)
                    elif self.slots.acquire(False):
                        self.pool.submit(self.dispatch,ev,s['epoch'])
            except (BridgeError,ValueError,OSError,websocket.WebSocketException) as exc:
                self.status=str(exc) if isinstance(exc,BridgeError) else 'QQ 事件未连接，请检查地址和令牌'
            finally:
                if conn: conn.close()
            time.sleep(2)

    def allowed(self,s,e):
        c=s['config']
        if self.stopping or c['delivery']=='off': return False
        if e['scope']=='private' and e['user_id']==c['admin']: return profile(s,'private:'+e['user_id'])['enabled']
        return c['delivery']=='live' and profile(s,e['scope']+':'+e['target_id'])['enabled']

    def dispatch(self,e,epoch,bounded=True):
        try:
            s=self.store.read()
            if epoch!=s['epoch'] or not self.allowed(s,e): return
            key=':'.join([s['config']['bot'],e['scope'],e['target_id'],e['message_id']])
            if self.store.claim(key): self.handle(e,s)
        except (BridgeError,ProviderError) as ex:
            self.record(str(ex))
            if e['scope']=='private' and e['user_id']==s['config']['admin']:
                try: self.send(s,e,'send_text','这次没有完成。'+str(ex))
                except Exception: pass
        except Exception as ex: self.record('任务失败（'+type(ex).__name__+'）')
        finally:
            if bounded:self.slots.release()

    def close_session(self):
        if self.session:self.session.stop()
        self.session=None

    def set_relay(self,enabled,key,s):
        with LOCK:
            current=self.store.read()
            if current['epoch']!=s['epoch'] or key!='private:'+current['config']['admin']:
                raise BridgeError('仅当前管理员私聊可切换 Codex')
            self.close_session()
            self.relay=(key,s['epoch']) if enabled else None
            with self.store.edit() as st:st['relay_enabled']=enabled

    def relay_input(self,e,s,p,key):
        c=s['config']
        current=self.store.read()
        admin=current['config']['admin']
        if (current['epoch']!=s['epoch'] or not current.get('relay_enabled') or
                e['scope']!='private' or e.get('sub_type','') not in ('','friend') or e['user_id']!=admin or e['target_id']!=admin or
                key!='private:'+admin or not self.allowed(current,e)):
            raise BridgeError('仅已启用工作模式的管理员私聊可以提交任务')
        root=self.store.root/'projects'/c['admin']/c['bot']
        with self.store.edit() as current:
            if current['epoch']!=s['epoch']:raise BridgeError('会话授权已变更')
            if not current.get('relay_thread') and not current.get('relay_space'):
                current['relay_space']=secrets.token_hex(16)
            space=current.get('relay_space')
        if space:
            if not re.fullmatch('[a-f0-9]{32}',space):raise BridgeError('会话目录无效')
            root=self.store.root/'conversations'/c['admin']/c['bot']/space
        secure_path(root,self.store.root);root.mkdir(parents=True,exist_ok=True)
        def remember(tid):
            with self.store.edit() as now:
                if now['epoch']!=s['epoch'] or self.session is not session or not now.get('relay_enabled'):raise BridgeError('私聊会话已变更')
                now['relay_thread']=tid
        def deliver(rev,text,files,music,usage,day):
            self.meter(usage,day)
            def send(method,*args):
                def valid():return self.session is session and session.valid(rev)
                if valid():self.send(s,e,method,*args,valid=valid)
            if isinstance(music,dict):
                platform=music.get('platform')
                if platform in ('netease','qqmusic') and profile(self.store.read(),key)['features'].get(platform):
                    send('send_song',platform,music.get('query',''))
            if text:guard_credentials(s,text)
            if text:send_answer(send,text,profile(self.store.read(),key)['features']['image_send'],codex=True)
            for path in files:
                secure_path(path,root);send('send_file',path)
                if path.suffix.lower() in ('.png','.jpg','.jpeg','.webp','.gif'):send('send_file',path,True)
        def failed(message):
            self.record(message)
            if self.session is session:self.send(s,e,'send_text',message)
        if not self.session or self.session.stopped or self.session_epoch!=s['epoch']:
            self.close_session()
            session=Conversation(root,c['relay_model'],self.effort('membership',c['relay_model'],c['relay_effort']),s.get('relay_thread'),remember,deliver,failed)
            self.session=session;self.session_epoch=s['epoch']
        session=self.session
        def prepare():
            if len(e['media'])>8:raise BridgeError('每条消息最多接收 8 个附件')
            current=self.store.read()
            if self.session is not session or current['epoch']!=s['epoch'] or not current.get('relay_enabled') or not self.allowed(current,e):
                raise BridgeError('私聊授权已变更')
            files=[get_bridge(s).fetch_media(item,secure_path(root/'收件',root)) for item in e['media']]
            platforms=[k for k in ('netease','qqmusic') if p['features'][k]]
            hints=MATH_PROMPT+'\n可用音乐平台：'+(', '.join(platforms) or '无')+'。'
            if files:hints+='附件：'+json.dumps([str(f.relative_to(root)) for f in files],ensure_ascii=False)+'。'
            return [{'type':'text','text':hints+'\n管理员消息：\n'+e['text']},*({'type':'localImage','path':str(f)} for f in files if f.suffix.lower() in ('.png','.jpg','.jpeg','.webp'))]
        session.submit(prepare,lambda:self.reserve(s,key,p['daily']))

    def send(self,s,e,method,*args,valid=None):
        if method in ('send_text','send_codex_text','send_song'):guard_credentials(s,*args)
        if method=='send_song':
            from shares import resolve_song
            platform,query=args
            current=self.store.read()
            if current['epoch']!=s['epoch'] or not self.allowed(current,e):raise BridgeError('会话授权已变更')
            if not profile(current,e['scope']+':'+e['target_id'])['features'].get(platform):return
            args=(platform,*resolve_song(platform,query))
            method='send_prepared_song'
        with LOCK:
            active=self.store.read()
            if valid and not valid():return
            if method=='send_prepared_song' and not profile(active,e['scope']+':'+e['target_id'])['features'].get(args[0]):return
            if s['epoch']!=active['epoch'] or not self.allowed(active,e): raise BridgeError("会话授权已变更")
            bridge=get_bridge(active)
            if method=='react': return bridge.react(e['group_id'],e['message_id'],*args)
            receipt=getattr(bridge,method)(e['scope'],e['target_id'],*args)
            if (e['scope']=='group' and e.get('user_id') and e.get('group_id')==e['target_id']
                    and method in ('send_text','send_voice','send_file','send_prepared_song')):
                rows=receipt if isinstance(receipt,list) else [receipt]
                ids={str(row['message_id']) for row in rows if isinstance(row,dict) and row.get('message_id') is not None}
                scope='group:'+e['target_id']
                version=profile(active,scope).get('study_generation',0)
                self.sent_turns.append((time.monotonic(),s['epoch'],e['target_id'],e['user_id'],ids,
                                        version,active.get('memory_version',{}).get(scope)))
            return receipt

    def scheduler(self):
        while not self.stopping:
            s=self.store.read()
            if not self.stopping and self.status=='QQ 已连接' and s['config']['delivery']=='live':
                for k,p in s['scopes'].items():
                    if not (k.startswith('group:') and p['enabled'] and p['features']['checkin']): continue
                    with LOCK:
                        now=self.store.read()
                        if self.stopping or s['epoch']!=now['epoch'] or now['scopes'].get(k)!=p: continue
                        mark=k+':'+today()
                        if now['marks'].get(mark): continue
                        # Reserve before transmission. An ambiguous timeout must never trigger a duplicate sign-in.
                        now['marks']={a:b for a,b in now['marks'].items() if a.endswith(today())}
                        now['marks'][mark]='已尝试'; self.store.save(now)
                        try:
                            get_bridge(now).checkin(k.split(':')[1])
                            with self.store.edit() as st: st['marks'][mark]='成功'
                        except BridgeError as ex: self.record(str(ex))
            time.sleep(2)

    def reserve(self,s,key,limit,on_granted=None):
        with self.store.edit() as st:
            day=today()
            if self.stopping or st['epoch']!=s['epoch']:return False
            usage=st['usage'].setdefault(day,{'requests':0,'input':0,'output':0,'scopes':{}})
            n=usage['scopes'].get(key,0)
            c=st['config']
            if usage['requests']>=c['daily'] or n>=limit or c['token_limit'] and usage['input']+usage['output']>=c['token_limit']:
                return False
            # Store.edit holds LOCK and persists only on normal exit. Launch failure
            # abandons this transaction without subtracting another request's slot.
            if on_granted:on_granted()
            usage['requests']+=1;usage['scopes'][key]=n+1
            return day

    def meter(self,result,day):
        with self.store.edit() as s:
            u=s['usage'].get(day)
            if u is None:return
            for out,k in [('input','input_tokens'),('output','output_tokens')]: u[out]+=max(0,int(result.get(k) or 0))

    def command(self,e,s,p,key):
        c=s['config'];txt=e['text'].strip(); admin=e['user_id']==c['admin']
        private=admin and e['scope']=='private' and e['target_id']==c['admin'] and e.get('sub_type','') in ('','friend')
        if admin and e['scope']=='private' and not private:return True
        # A shared card title or quoted payload never supplies an administrator command.
        if admin and (txt.startswith('/') or txt in ('1','2','3','4')):
            if any(seg.get('type') not in ('text','at','reply') for seg in e.get('segments',[])):return True
        say=lambda t:self.send(s,e,'send_text',t)
        if not admin: return is_mode_command(txt) or txt=='/codex' or txt.startswith(('/确认 ','/群 '))
        feature_names=dict(语音='voice',识图='image_read',发题解图='image_send',识表情='sticker_read',发表情='sticker_send',贴表情='reaction',拍一拍='poke',网易云='netease',QQ音乐='qqmusic',B站='bili',打卡='checkin')
        change=re.fullmatch(r'/群\s+([1-9]\d{3,15})\s+(开启|关闭)\s*(\S+)',txt) if private else None
        local=re.fullmatch(r'/功能\s+(开启|关闭)\s*(\S+)',unicodedata.normalize('NFKC',txt).strip()) if e['mentioned'] or private else None
        if change or local:
            dest='group:'+change[1] if change else key
            verb,feature=change.groups()[1:] if change else local.groups()
            if dest not in s['scopes'] and dest!=key:say('这个群还没有会话配置。');return True
            if feature not in feature_names or (feature=='打卡' and dest.startswith('private:')):
                say('可用功能：'+ '、'.join(k for k in feature_names if k!='打卡' or dest.startswith('group:')));return True
            set_scope(self.store,dest,{'features':{feature_names[feature]:verb=='开启'}})
            say('已'+verb+feature+'。');return True
        if private and txt.startswith('/群 '):
            match=re.fullmatch(r'/群\s+([1-9]\d{3,15})\s+(活跃水群|潜水闭麦|学习答疑|说)\s*([\s\S]*)',txt)
            if not match: say('用法：/群 群号 学习答疑，或 /群 群号 说 内容');return True
            group_id,verb,body=match.groups(); dest='group:'+group_id
            if dest not in s['scopes']: say('请先在控制台添加这个群。');return True
            if verb!='说':
                mode=next(k for k,m in MODES.items() if m['name']==verb)
                set_scope(self.store,dest,{'mode':mode});say('已更新该群的模式。');return True
            if not body or SENSITIVE.search(body): say('内容为空或包含隐私信息。');return True
            if c['delivery']!='live' or not s['scopes'][dest]['enabled']: say('当前发送范围没有开放这个群。');return True
            self.send(s,{**e,'scope':'group','target_id':group_id,'group_id':group_id},'send_text',body)
            say('已发送。');return True
        if is_mode_command(txt):
            if not (private or e['mentioned']):return True
            self.menu[key]=(s['epoch'],time.monotonic()+120)
            say('两分钟内回复一个数字切换模式：\n1 活跃水群\n2 潜水闭麦\n3 学习答疑'+('\n4 Codex 私聊（需再确认）' if private else ''));return True
        selection=self.menu.get(key)
        if selection and selection[0]==s['epoch'] and time.monotonic()<selection[1] and txt in ('1','2','3','4'):
            self.menu.pop(key,None)
            if txt!='4':
                mode=list(MODES)[int(txt)-1];set_scope(self.store,key,{'mode':mode})
                if private:self.set_relay(False,key,s)
                say('好 切到'+MODES[mode]['name']+'了');return True
            if private: txt='/codex'
        if not private: return False
        if txt=='/codex':
            code=str(secrets.randbelow(900000)+100000)
            self.challenges[key]=(code,time.monotonic()+120,s['epoch'])
            say('该模式风险很大。你的消息和附件将交给本机 Codex，可在专用工作区读写文件。结果仅回到你的私聊。模型为 '+(c['relay_model'] or 'Codex 默认')+'。两分钟内回复 /确认 '+code+' 开启，随时发 /退出。');return True
        if txt.startswith('/确认 '):
            record=self.challenges.pop(key,None)
            if record and record[2]==s['epoch'] and record[1]>time.monotonic() and secrets.compare_digest(record[0].encode(),txt[4:].strip().encode()):
                self.set_relay(True,key,s);say('Codex 私聊已开启。')
            else: say('确认码无效或已过期，请重新发 /codex。')
            return True
        if txt=='/退出':
            self.set_relay(False,key,s);self.challenges.pop(key,None);say('已退出 Codex 私聊。');return True
        if not s.get('relay_enabled') and self.relay!=(key,s['epoch']):return False
        if re.fullmatch(r'/?(?:换(?:一?个|新)?对话|新对话|新建对话)[吧。！! ]*',txt):
            self.close_session()
            with self.store.edit() as st:
                st['relay_thread']=''
                st['relay_space']=secrets.token_hex(16)
            say('好，下一条从新的 Codex 对话开始。');return True
        if txt in ('/停止','/stop'):
            self.close_session();say('已停止本轮，当前对话已保留。');return True
        self.relay_input(e,s,p,key)
        return True

    def effort(self,provider,model,value):
        if provider=='membership': return value if value in self.catalog.get(model,[]) else 'default'
        if provider=='local':
            levels={'gpt-oss:20b':['low','medium','high'],'gpt-oss:120b':['low','medium','high']}.get(model,[])
        else:
            host=urlsplit(self.store.read()['config']['api_base']).hostname
            levels=(['none','low','high','max'] if host=='api.deepseek.com' and model in ('deepseek-flash','deepseek-v4-pro') else
                    ['none','low','medium','high','xhigh'] if host=='api.openai.com' and model in ('gpt-5.4','gpt-5.4-2026-03-05') else [])
        return value if value in levels else 'default'

    def remember_proposal(self,e,s,key,person,text,value,allow_person,samples,shown_notes):
        if not isinstance(value,dict) or not usable_memory_source(text):return
        topic=proposed_topic(value,text)
        if not topic and not any(value.get(k) for k in ('group_note','person_note')):return
        with self.store.edit() as st:
            def available(target):
                return profile(st,target)['memory'] and st.get('memory_version',{}).get(target)==s.get('memory_version',{}).get(target)
            if st['epoch']!=s['epoch'] or not self.allowed(st,e) or not available(key):return
            eligible={ref:row for ref,row in samples.items() if available(row['speaker']) and row['version']==st.get('memory_version',{}).get(row['speaker'])}
            for field,target in (('group_note',key),('person_note',person)):
                if '当前' not in eligible or (target==person and not allow_person):continue
                draft=value.get(field)
                summary=proposed_note(draft,eligible,'当前',target==person)
                if not summary:continue
                notes=st.setdefault('memory_notes',{}).setdefault(target,[])
                old=draft.get('replaces')
                if old in shown_notes.get(target,[]):
                    if old not in notes:continue
                    notes.remove(old)
                if summary in notes:notes.remove(summary)
                notes.append(summary)
                del notes[:-64]
            if not topic:return
            topics=st['groups'].setdefault(key,{})
            stats=st.setdefault('topic_counts',{}).get(key)
            if stats is None:
                stats={'total':sum(topics.values()),'topics':dict(topics)}
                st['topic_counts'][key]=stats
            stats['total']+=1
            counts=stats['topics']
            if topic in counts or len(counts)<128:counts[topic]=counts.get(topic,0)+1
            if topic in topics:
                topics[topic]+=1
                return
            now=int(time.time())
            pending=st.setdefault('pending_topics',{}).setdefault(key,{})
            for digest in list(pending):
                if now-pending[digest][0]>30*86400:del pending[digest]
            def fingerprint(value):
                return hashlib.sha256((key+'|'+value).encode()).hexdigest()
            label=fingerprint(topic)
            speaker=fingerprint(person)
            message=fingerprint(str(e['message_id']))
            first=pending.get(label)
            if first and message!=first[2] and (speaker!=first[1] or now-first[0]>=86400):
                if len(topics)<64:topics[topic]=2
                del pending[label]
            elif not first:
                if len(pending)>=64:del pending[next(iter(pending))]
                pending[label]=[now,speaker,message]

    def study_input(self,s,key,event,text,media,read_images,now,directed):
        """Resolve one bounded study task locally before building a model request."""
        author=event['user_id']
        reply=event['reply_id']
        photos=[item for item in media if item['type']=='image' and not item['sticker']]
        academic_request=re.search(
            r'(?:比较|对比)(?:一下)?(?:这|那)?(?:两|二|几|这两|\d+)?(?:张|幅|个)?(?:题图|图)|求解|求证|求值|计算(?!机)|解方程|解不等式|怎么(?:解|算|证明|推导)|'
            r'(?:等于|相差|相隔)多少|相隔几天|^证明|如何(?:证明|推导|求)|求.{0,20}(?:值|面积|周长)',text)
        expression=re.fullmatch(r'[\dxyz()（）.\s]+(?:[+×÷=*/−-][\dxyz()（）.\s]+)+[?？]?',text.strip(),re.I)
        date=re.fullmatch(r'(?:\d{4}[-/])?\d{1,2}[-/]\d{1,2}',text.strip())
        schedule=re.search(r'聚餐|开会|会议|集合|签到|放假|聚会|吃饭|约饭|活动通知|日程|安排在|改到',text)
        subject=re.search(r'题|图中|图里|定律|定理|公式|函数|方程|物理|数学|化学|历史|语法|单词|诗句|原理|浮力|速度|加速度|摩擦',text)
        asks=re.search(r'请问|请教|为什么|什么意思|是多少|是什么|怎么|如何|请解释|请分析',text)
        question=bool(academic_request or expression and not date or subject and asks and not schedule)
        points_back=re.search(r'(?:这|上|那)(?:一?道)?题|(?:这张|上张|刚才的)?图(?:里|中|上|片中)|第[一二三四五六七八九十\d]+[问小题]|上一步|再讲一遍|(?:接着|继续)(?:讲|算|解|推导)|^(?:接着|继续)[。！!？?\s]*$',text)
        brief_help=re.fullmatch(r'(?:麻烦|请)?(?:帮我)?(?:看看|看一下)[吧呀吗？?。！!\s]*',text.strip())
        # A new concrete exercise or a newly attached photo starts its own task.
        independent=re.search(r'求解\s*\S|计算\s*[-+\d(]|[\dxyz]\s*[=+*/×÷]\s*[\dxyz]',text,re.I)
        new_task=re.search(r'另(?:一|外一?)道|换(?:一|个)?题|新题|^.{0,5}(?:求解|求证|求值|计算)',text)
        current=profile(s,key)
        version=current.get('study_generation',0)
        image_version=current.get('image_generation',0)
        versions=s.get('memory_version',{})
        scope=(s['epoch'],key)
        with LOCK:
            for k,v in list(self.study_threads.items()):
                if now-v['time']>=180:
                    del self.study_threads[k]
            recent=[v for k,v in reversed(self.study_threads.items())
                    if k[:2]==scope and v['version']==version and
                    v['memory']==(versions.get(key),versions.get('private:'+v['owner']))]
            parent=None
            if reply:
                parent=next((v for v in recent if v['id']==reply),None)
            elif not (photos or schedule or new_task):
                candidate=next((v for v in recent if v['owner']==author),None)
                if study_condition(text,candidate) or not independent and (points_back or brief_help or directed and not text.strip()):
                    parent=candidate
            triggered=bool(directed or question or parent)
            previous=parent['photos'] if parent and read_images and parent['image_version']==image_version else []
            chosen=study_photos(previous,photos,'引用图' if reply else '近期题图')
            context=None
            conditions=list(parent['conditions']) if parent else []
            if parent:
                context={'来源':'明确引用' if reply else '本人近期题目','消息编号':parent['id'],
                         '原题':parent['original'],'对应消息':parent['text']}
                if conditions:context['此前条件']=list(conditions)
                if parent.get('answer'):context['上次解答']=parent['answer']
            if (photos or triggered and text.strip()) and (not parent or parent['owner']==author):
                if study_condition(text,parent) and text not in conditions:conditions.append(text[:320])
                record={'conditions':conditions[-8:],'id':event['message_id'],'owner':author,'time':now,'version':version,
                        'image_version':image_version,'memory':(versions.get(key),versions.get('private:'+author)),
                        'original':parent['original'] if parent else text,'text':text,'photos':study_photos([],photos,'') if photos else chosen}
                self.study_threads[scope+(event['message_id'],)]=record
                while len(self.study_threads)>128:self.study_threads.popitem(last=False)
            return triggered,chosen,context

    def audience(self,e,s,text,names,hist,now,sample):
        """Use QQ's actual addressing first, then the nearest conversation."""
        if e['mentioned']:return 'bot'
        if any(seg.get('type')=='at' for seg in e['segments']):return 'other'
        scope='group:'+e['target_id']
        version=(profile(s,scope).get('study_generation',0),s.get('memory_version',{}).get(scope))
        with LOCK:
            turns=[turn for turn in reversed(self.sent_turns)
                   if turn[1:3]==(s['epoch'],e['target_id']) and now-turn[0]<600 and turn[5:]==version]
        if e['reply_id']:
            return 'bot' if any(e['reply_id'] in turn[4] for turn in turns) else 'other'
        if addressed_name(text,names):return 'bot'
        recent=[(ts,row) for ts,row in list(hist) if now-ts<120 and '_speaker' in row]
        others={row.get('_nickname') for _,row in recent if row['_speaker']!=e['user_id']}
        if addressed_name(text,others-names):return 'other'
        if re.match(r'(?:小[\u4e00-\u9fff]{1,3}|[\w]{1,5}同学|老师|班长|大家|各位)[,，:：、\s]',text):
            return 'other'
        follow=re.search(r'你|再(?:来|发|说|讲)|刚才|上句|接着|继续|为什么|为啥|怎么|咋|哪|[吗嘛呢?？]',text)
        short_response=re.fullmatch(r'(?:嗯+|好呀?|确实|原来如此|我也是|有道理|换一个|展开讲讲|说下去|没听清)[呀啊嘛吧。！!～~ ]*',text.strip())
        uninterrupted=turns and all(row['_speaker']==e['user_id'] and row.get('_audience')!='other'
                                    for ts,row in recent if ts>turns[0][0])
        if turns and now-turns[0][0]<90 and turns[0][3]==e['user_id'] and uninterrupted and (follow or sample or short_response):
            return 'bot'
        return 'uncertain' if (follow or sample) else 'ambient'

    def play_sample(self,e,s,key,p):
        from voices import library
        with LOCK:
            current=profile(self.store.read(),key)
            if current['card']!=p['card']:return
            if not current['features'].get('voice'):
                self.send(s,e,'send_text','这个会话的「发 QQ 语音」还没开启。')
                return
            clips=list(library(self.store,current['card']).values())
            if not clips:
                self.send(s,e,'send_text','这张人物卡的语音包是空的，导入一条就能听啦。')
                return
            greetings=[clip for clip in clips if re.search('你好|在呢|嗨|哈喽',clip.stem)]
            try:self.send(s,e,'send_voice',random.choice(greetings or clips))
            except BridgeError:
                self.record('发送语音失败，请检查 QQ 适配器的 record 发送和音频转换')
                self.send(s,e,'send_text','刚才那条语音没发出去，QQ 接口没有确认成功。')

    def handle(self,e,s):
        key=e['scope']+':'+e['target_id'];p=profile(s,key)
        guard_credentials(s,e['text'])
        if self.command(e,s,p,key): return
        if not p['enabled']: return
        group=e['scope']=='group';mode=p['mode'];now=time.monotonic()
        directed=not group or e['mentioned']
        text=clean(e['text'],3200)
        hist=self.history.setdefault((s['epoch'],key,mode=='study'),collections.deque(maxlen=10))
        names={'小龙娘',s['cards'][p['card']]['name']}
        sample=voice_sample_request(text,names)
        audience='bot' if not group or e['mentioned'] else 'ambient'
        if group and mode!='study':
            audience=self.audience(e,s,text,names,hist,now,sample)
        if group and audience!='other' and direct_quiet_request(e['text']):
            self.until[key]=now+900;return
        if group and not directed and now<self.until.get(key,0): return
        from shares import enrich, music_request, public_ids
        f=p['features']
        song_id,video_id=public_ids(e['text'])
        for card_song,card_video in e.get('public_cards',[]):
            if card_song and f[card_song[0]]:song_id=card_song
            if card_video and f['bili']:video_id=card_video
        resources=(song_id,video_id)
        if e.get('has_json_card') and not (song_id or video_id or e['text'].strip() or e['media']):return
        guard_credentials(s,resources)
        song=music_request(e['text'],f)
        if song or e['text'].strip().startswith('/发歌 '):
            if directed and song:self.send(s,e,'send_song',*song)
            return
        media=[i for i in e['media'] if i['type'] in ('image','mface') and f['sticker_read' if i['sticker'] else 'image_read']]
        if mode!='study':media=media[:2]
        if sample and audience=='bot':
            self.play_sample(e,s,key,p)
            return
        task_context=None
        if mode=='study':
            triggered,media,task_context=self.study_input(s,key,e,text,media,f['image_read'],now,directed)
            if not triggered:return
        person='private:'+e['user_id']
        with self.store.edit() as st:
            if st['epoch']!=s['epoch'] or not self.allowed(st,e):return
            scope_memory=profile(st,key)['memory']
            person_memory=profile(st,person)['memory']
            if group and scope_memory:
                st['groups'].setdefault(key,{})
            if scope_memory:
                targets=([key] if group else [])+([person] if person_memory else [])
                for target in targets:
                    obs=st.setdefault('observations',{}).setdefault(target,{})
                    obs['count']=obs.get('count',0)+1
                    obs['last']=int(time.time())
                    if target==person and e.get('name'):obs['name']=clean(e['name'],80)
                    if any(i.get('sticker') for i in e['media']) or '[QQ表情 ' in text:
                        obs['stickers']=obs.get('stickers',0)+1
            interests=st['people'].get(e['user_id'],[]) if person_memory and scope_memory else []
            topics=st['groups'].get(key,{}) if group and scope_memory else {}
        notes=st.get('memory_notes',{})
        samples={}
        speakers={}
        past=[]
        for ts,row in ([] if mode=='study' and group else list(hist)):
            if now-ts>=600:continue
            public={k:v for k,v in row.items() if not k.startswith('_')}
            source=row.get('_source')
            if source and group and scope_memory and source['scope_version']==st.get('memory_version',{}).get(key) and source['version']==st.get('memory_version',{}).get(source['speaker']) and profile(st,source['speaker'])['memory']:
                ref='上文'+str(len(past)+1)
                samples[ref]=source
                public['记忆编号']=ref
                public['发言者']=speakers.setdefault(source['speaker'],len(speakers)+1)
            if '_speaker' in row:public['与本条同一发言人']=row['_speaker']==e['user_id']
            if row.get('_audience') in ('bot','other'):public['当时对象']='机器人' if row['_audience']=='bot' else '其他群友'
            past.append(public)
        current={'text':text,'id':e['message_id']}
        if group and mode!='study':
            current.update(_speaker=e['user_id'],_nickname=e.get('name',''),_audience=audience)
        if group and scope_memory and person_memory and usable_memory_source(text):
            samples['当前']=current['_source']={'text':text,'speaker':person,'name':e.get('name',''),'version':st.get('memory_version',{}).get(person),'scope_version':st.get('memory_version',{}).get(key)}
        hist.append((now,current))
        if audience=='other':return
        consider_recipient=group and mode=='active' and audience=='uncertain' and p['activity']>0
        if group and not directed and audience!='bot' and not consider_recipient and mode!='study':
            if now-self.last.get(key,0)<MODES[mode]['cooldown'] or random.random()>MODES[mode]['chance']*p['activity']/100: return
        self.last[key]=now
        c=s['config']
        with tempfile.TemporaryDirectory() as td:
            folder=Path(td)
            imgs=[]
            image_order=[]
            for item in media:
                path=get_bridge(s).fetch_media(item,folder)
                valid=valid_images([{'data':path.read_bytes(),'sticker':item['sticker']}],f)
                if valid:
                    imgs.extend(valid)
                    if mode=='study':image_order.append(item['source_label'])
            from voices import library as voice_library
            clips=voice_library(self.store,p['card']) if f.get('voice') else {}
            library=sticker_library(s,key) if f['sticker_send'] else {}
            payload={'消息':text,'刚刚的对话':[v for v in past],'被点名':directed,'群名':p['name'] if group else '',
                     '会话约定':clean(p['instructions']),
                     '公开兴趣':interests,'本群话题':topics,'上次的心情':self.mood.get((s['epoch'],key),'平静'),'可用互动':[k for k,v in f.items() if v],
                     '可用表情编号':['76','66'],'已收藏':{digest:entry[1] for digest,entry in library.items()}}
            if image_order:payload['图片顺序']=image_order
            if task_context:payload['关联学习任务']=task_context
            if clips:payload['本角色可发语音']={i:clean(path.stem,110) for i,path in clips.items()}
            shown_notes={}
            if scope_memory:
                query=text+' '+ ' '.join(row.get('text','') for row in past[-3:])
                if person_memory:
                    shown_notes[person]=recall_notes(notes.get(person,[]),query)
                    payload['个人公开印象']=shown_notes[person]
                if group:
                    shown_notes[key]=recall_notes(notes.get(key,[]),query)
                    payload['本群交流印象']=shown_notes[key]
            if '当前' in samples:
                payload['当前记忆编号']='当前'
                payload['当前发言者']=speakers.setdefault(person,len(speakers)+1)
            payload['分享内容']=enrich(resources,f)
            system=system_prompt(mode,s['cards'][p['card']]['prompt'])+'\n'+MATH_PROMPT+' 若公式使用少见记号，同时给出 plain_reply，以人能直接阅读的中文和数学符号描述相同的解题内容。'
            if group and scope_memory and usable_memory_source(text):
                system+=MEMORY_PROMPT
                known_topics=st.get('topic_counts',{}).get(key,{}).get('topics',{})
                payload['已归类的话题名称']=sorted(known_topics,key=known_topics.get,reverse=True)[:12]
                if not person_memory:system+=' 当前发言仅可用于主要话题统计，勿生成文字记忆。'
            if f['netease'] or f['qqmusic']:
                system+=' 用户要点歌、发歌或把刚聊的歌曲发成卡片时，输出 music 字段 {"platform":"netease 或 qqmusic","query":"歌手 歌名"}，仅选已启用的平台。没限定歌名可以推荐一首，已经推荐过就沿用原曲。程序会实际发送卡片，此时 reply 留空。'
            if sample:payload['对方可能在请求播放一段预录语音']=True
            if group and mode!='study':
                payload['本地称呼线索']={'bot':'对机器人说','ambient':'没有明确对象','uncertain':'需要结合上下文判断'}[audience]
                system+=' 群聊先判断当前消息在跟谁说话。结合最近人和机器人的话以及同一发言人标记，返回 addressed_to 字段，值为 bot、other 或 group。别人之间的问答、转述不接，无法确认是在叫你时不要执行语音等请求。直接对你说话时自然回应。若对方在叫你发一段语音，只需判断对象，程序会按语音开关和当前角色语音库播放或说明原因。'
            if clips:system+=' 可选 voice 字段填写本角色语音编号。文件名是台词提示，只有台词贴合当下才选，不替代实际解题或交付；语音已能表达时 reply 可留空。'
            req=dict(system=system,user=json.dumps(payload,ensure_ascii=False),model=p['model'],
                     images=imgs,effort=self.effort(p['provider'],p['model'],p['effort']),max_output_tokens=2400 if mode=='study' else 400)
            cfg={**c,'provider':p['provider']}
            if p['provider']=='api' and s['secrets'].get('api_key'): cfg['api_key']=protect(s['secrets']['api_key'],True)
            if p['provider']=='local' and s['secrets'].get('local_key'):cfg['local_key']=protect(s['secrets']['local_key'],True)
            guard_credentials(s,req['system'],payload)
            day=None
            def start_inference(launch=None):
                nonlocal day
                process=None
                def create_process():
                    nonlocal process
                    process=launch()
                with LOCK:
                    active=self.store.read()
                    current=profile(active,key)
                    if (not self.allowed(active,e) or current.get('study_generation')!=p.get('study_generation')
                            or current.get('image_generation')!=p.get('image_generation')
                            or active.get('memory_version',{})!=s.get('memory_version',{})):
                        raise InferenceSkipped()
                    day=self.reserve(s,key,current['daily'],create_process if launch else None)
                    if not day:raise InferenceSkipped()
                return process
            try:result=generate(cfg,req,membership,start_inference)
            except InferenceSkipped:return
            self.meter(result,day)
            raw=result['text'].strip()
            try: a=json.loads(re.sub(r'^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$','',raw))
            except (ValueError,TypeError): raise ProviderError("模型回复格式异常，可重试此题") from None
            if not isinstance(a,dict): raise ProviderError('模型返回无效')
            guard_credentials(s,a)
            if group and scope_memory:
                self.remember_proposal(e,s,key,person,text,a.get('memory'),person_memory,samples,shown_notes)
            if group and mode!='study' and audience!='bot':
                if a.get('addressed_to')=='other' or (consider_recipient or sample) and a.get('addressed_to')!='bot':
                    return
            if sample and a.get('addressed_to')=='bot':
                self.play_sample(e,s,key,p)
                return
            music=a.get('music')
            if directed and isinstance(music,dict) and music.get('platform') in ('netease','qqmusic') and f[music['platform']] and isinstance(music.get('query'),str):
                self.send(s,e,'send_song',music['platform'],music['query'])
                hist.append((now,{'机器人':'分享了《'+clean(music['query'],100)+'》'}));return
            if a.get('mood') in ('平静','轻快','好奇','心软','想安静'): self.mood[(s['epoch'],key)]=a['mood']
            reply=str(a.get('reply') or '').strip()
            if SENSITIVE.search(reply): self.record('隐私规则拦截了一条回复');return
            if reply:
                plain=a.get('plain_reply')
                if not isinstance(plain,str) or SENSITIVE.search(plain):plain=''
                send_answer(lambda method,*args:self.send(s,e,method,*args),reply,f['image_send'],a.get('study_solution') is True,plain_reply=plain)
                hist.append((now,{'机器人':reply[:3200]}))
                if mode=='study':
                    with LOCK:
                        entry=self.study_threads.get((s['epoch'],key,e['message_id']))
                        if entry:entry['answer']=clean(reply,1600)
            choice=a.get('voice')
            if isinstance(choice,str) and choice in clips:
                with LOCK:
                    current=profile(self.store.read(),key)
                    clip=clips[choice]
                    if current['features']['voice'] and current['card']==p['card'] and choice in voice_library(self.store,p['card']):
                        self.send(s,e,'send_voice',clip)
            if mode=='study': return
            collect=a.get('collect')
            if scope_memory and person_memory and type(collect)==int and 0<=collect<len(imgs) and imgs[collect]['is_sticker']:
                img=imgs[collect];digest=hashlib.sha256(img['data']).hexdigest()
                with self.store.edit() as st:
                    if st['epoch']==s['epoch'] and profile(st,key)['memory'] and profile(st,person)['memory']:
                        existing=sticker_library(st,key)
                        owner='shared' if group else key
                        if digest not in existing and len(existing)<(256 if group else 48):
                            directory=self.store.root/'stickers'/owner.replace(':','-');directory.mkdir(parents=True,exist_ok=True)
                            (directory/digest).write_bytes(img['data'])
                            st['stickers'].setdefault(owner,{})[digest]=clean(a.get('caption'),60)
            action=a.get('social')
            if action in ('reaction','poke','sticker'):
                mark=(s['epoch'],key,action)
                if now-self.social_last.get(mark,0)<(120 if action=='poke' else 25): return
                self.social_last[mark]=now
            if action=='reaction' and f['reaction'] and group and a.get('emoji_id') in ('76','66'): self.send(s,e,'react',a['emoji_id'])
            elif action=='poke' and f['poke']: self.send(s,e,'poke',e['user_id'])
            elif action=='sticker' and f['sticker_send'] and isinstance(a.get('sticker_id'),str) and a['sticker_id'] in library:
                owner=library[a['sticker_id']][0]
                if profile(self.store.read(),key)['features']['sticker_send']:
                    self.send(s,e,'send_file',self.store.root/'stickers'/owner.replace(':','-')/a['sticker_id'],True)
