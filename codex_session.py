"""One app-server thread per private QQ conversation. New input steers the active turn."""
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from codex_relay import BridgeError, codex_executable, changed_files, inventory, launch_options, secure_path

class RPCError(BridgeError): pass

class AppServer:
    def __init__(self,root,events):
        self.events=events
        self.waiters={}
        self.lock=threading.Lock()
        self.seq=0
        self.closed=False
        env={k:v for k,v in os.environ.items() if k.upper() in {'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA','COMSPEC','USERNAME','USERDOMAIN','HOMEDRIVE','HOMEPATH','CODEX_HOME'}}
        args=[codex_executable(),'app-server','--listen','stdio://',*launch_options(root),'-c','approval_policy="never"','-c','model_provider="openai"']
        # Keep the one project helper. Do not expose user-installed MCP servers to QQ.
        import tomllib
        cfg=Path(env.get('CODEX_HOME',Path.home()/'.codex'))/'config.toml'
        if cfg.is_file():
            with cfg.open('rb') as f: names=tomllib.load(f).get('mcp_servers',{})
            for name in names:
                if name!='xiaolongniang_project':
                    if not re.fullmatch('[a-zA-Z0-9_-]+',name):raise BridgeError('无法隔离自定义 MCP 配置')
                    args+=['-c','mcp_servers.'+name+'.enabled=false']
        self.proc=subprocess.Popen(args,cwd=root,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                   text=True,encoding='utf-8',errors='replace',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        threading.Thread(target=self.reader,daemon=True).start()
        try:
            self.call('initialize',{'clientInfo':{'name':'xiaolongniang_qq','version':'1.0'},'capabilities':{'experimentalApi':True}})
            self.write({'method':'initialized','params':{}})
            config=self.call('config/read',{}).get('config',{})
            if any(k!='xiaolongniang_project' and v.get('enabled',True) for k,v in (config.get('mcp_servers') or {}).items()):
                raise BridgeError('Codex 配置包含工作区以外的 MCP 服务')
        except Exception:
            self.close();raise

    def write(self,obj):
        with self.lock:
            if self.closed: raise BridgeError('Codex 连接已关闭')
            self.proc.stdin.write(json.dumps(obj,ensure_ascii=False)+'\n');self.proc.stdin.flush()

    def reader(self):
        try:
            for line in self.proc.stdout:
                obj=json.loads(line)
                if 'method' in obj and 'id' in obj:
                    self.write({'id':obj['id'],'error':{'code':-32601,'message':'Unavailable to QQ'}})
                elif 'id' in obj:
                    with self.lock: waiter=self.waiters.pop(obj['id'],None)
                    if waiter: waiter.put(obj)
                elif 'method' in obj:self.events.put(('rpc',obj))
        except (ValueError,OSError,BridgeError): pass
        finally:
            with self.lock:
                self.closed=True
                for w in self.waiters.values(): w.put({})
                self.waiters.clear()
            self.events.put(('disconnect',None))

    def call(self,method,params):
        waiter=queue.Queue(1)
        with self.lock:
            self.seq+=1;idx=self.seq;self.waiters[idx]=waiter
        self.write({'method':method,'params':params,'id':idx})
        try: response=waiter.get(timeout=45)
        except queue.Empty:raise BridgeError('Codex 请求超时：'+method) from None
        if 'result' not in response:raise RPCError('Codex 请求未完成：'+method)
        return response['result']

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:self.proc.kill()

class Conversation:
    def __init__(self,root,model,effort,thread_id,remember,deliver,failed):
        self.root=Path(root)
        self.out=secure_path(self.root/'交付',self.root);self.out.mkdir(exist_ok=True)
        self.model,self.effort=model,effort
        self.thread_id=thread_id
        self.remember,self.deliver,self.failed=remember,deliver,failed
        self.events=queue.Queue()
        self.revision=0;self.stopped=False
        self.guard=threading.Lock()
        self.server=None;self.turn=None
        self.current=None
        self.last_used=time.monotonic()
        threading.Thread(target=self.loop,daemon=True).start()

    def submit(self,prepare,reserve):
        with self.guard:
            if self.stopped:raise BridgeError('Codex 对话已关闭')
            self.revision+=1
            self.events.put(('input',(self.revision,prepare,reserve)))

    def stop(self):
        with self.guard:
            self.stopped=True;self.revision+=1
            self.events.put(('close',None))

    def valid(self,revision):
        with self.guard:return not self.stopped and revision==self.revision

    def connect(self):
        if self.server:return
        from codex_relay import require_membership
        require_membership()
        self.server=AppServer(self.root,self.events)
        params={'cwd':str(self.root),'runtimeWorkspaceRoots':[str(self.root)],'approvalPolicy':'never','permissions':'xiaolongniang','modelProvider':'openai','developerInstructions':
                '你正在回应管理员 QQ 私聊。新输入立即指导当前任务。最终答复一次交付，保留用户所需编号和格式。文件放交付目录顶层。需要发音乐时，按本轮给出的可用平台调用 xiaolongniang_project.prepare_music_card，沿用上下文歌曲。'}
        if self.model:params['model']=self.model
        if self.thread_id:
            params['threadId']=str(uuid.UUID(self.thread_id))
            result=self.server.call('thread/resume',params)
        else:result=self.server.call('thread/start',dict(params,selectedCapabilityRoots=[]))
        self.thread_id=result['thread']['id'];self.remember(self.thread_id)

    def input(self,revision,prepare,reserve):
        self.connect()
        content=prepare()
        if self.stopped:return
        params={'threadId':self.thread_id,'input':content}
        day=None
        if self.turn:
            day=reserve()
            if not day:
                self.current['revision']=revision
                self.failed('今日额度已用完，上一项任务仍继续。')
                return
            try:
                self.server.call('turn/steer',dict(params,expectedTurnId=self.turn))
                self.current.update(revision=revision,text=None,music=None)
                return
            except RPCError:
                # Handle completion racing the steer. Never duplicate input on an ambiguous timeout.
                thread=self.server.call('thread/read',{'threadId':self.thread_id,'includeTurns':True})['thread']
                if any(t['id']==self.turn and t['status']=='inProgress' for t in thread.get('turns',[])):raise
        if self.model:params['model']=self.model
        if self.effort!='default':params['effort']=self.effort
        before=inventory(self.out,self.root)
        if day is None:day=reserve()
        if not day:
            self.failed('今日额度已用完。')
            return
        self.turn=self.server.call('turn/start',params)['turn']['id']
        self.current={'day':day,'revision':revision,'text':None,'music':None,'before':before,'usage':{}}

    def notification(self,obj):
        p=obj.get('params',{});method=obj['method']
        if not self.current or p.get('threadId')!=self.thread_id:return
        tid=p.get('turnId') or (p.get('turn') or {}).get('id')
        if tid!=self.turn:return
        cur=self.current
        if method=='item/completed':
            item=p['item']
            if item['type']=='agentMessage' and item.get('phase')!='commentary':cur['text']=item.get('text')
            if item['type']=='mcpToolCall' and item.get('server')=='xiaolongniang_project' and item.get('tool')=='prepare_music_card' and item.get('status')=='completed' and not item.get('error'):
                cur['music']=item.get('arguments')
        elif method=='thread/tokenUsage/updated':
            last=p['tokenUsage'].get('last',{});cur['usage']={'input_tokens':last.get('inputTokens',0),'output_tokens':last.get('outputTokens',0)}
        elif method=='turn/completed':
            self.turn=self.current=None
            if not self.valid(cur['revision']):return
            if p['turn']['status']!='completed':raise BridgeError('Codex 本轮已中断或执行失败')
            files=changed_files(self.out,self.root,cur['before'])
            self.deliver(cur['revision'],cur['text'],files,cur['music'],cur['usage'],cur['day'])

    def loop(self):
        try:
            while not self.stopped:
                try:kind,data=self.events.get(timeout=1)
                except queue.Empty:
                    if self.turn and time.monotonic()-self.last_used>1200:raise BridgeError('Codex 长时间未返回事件')
                    continue
                self.last_used=time.monotonic()
                if kind=='close':break
                if kind=='input':self.input(*data)
                elif kind=='rpc':self.notification(data)
                elif kind=='disconnect':raise BridgeError('Codex 本机连接已断开，可在同一对话重试')
        except Exception as ex:
            if not self.stopped:self.failed(str(ex) if isinstance(ex,BridgeError) else 'Codex 连接出错（'+type(ex).__name__+'）')
        finally:
            with self.guard:self.stopped=True
            if self.server:
                if self.turn and not self.server.closed:
                    try:self.server.call('turn/interrupt',{'threadId':self.thread_id,'turnId':self.turn})
                    except Exception:pass
                self.server.close()
