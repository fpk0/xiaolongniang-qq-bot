"""Codex CLI transport. Only the selected thread and its delivery directory are used."""
import hashlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

MAX_FILE = 32 * 1024 * 1024
class BridgeError(RuntimeError):
    pass

@functools.lru_cache(maxsize=1)
def codex_executable():
    exe=shutil.which('codex.exe' if os.name=='nt' else 'codex')
    if exe: return exe
    if os.name=='nt':
        launcher=shutil.which('codex.cmd')
        if launcher:
            package=Path(launcher).parent/'node_modules'/'@openai'/'codex'
            for arch in ('x86_64-pc-windows-msvc','aarch64-pc-windows-msvc'):
                for vendor in [package/'vendor',*package.glob('node_modules/@openai/codex-win32-*/vendor')]:
                    binary=vendor/arch/'codex'/'codex.exe'
                    if binary.is_file():return str(binary)
        command="(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"
        try:
            location=subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',command],timeout=12,creationflags=subprocess.CREATE_NO_WINDOW).decode(errors='replace').strip()
            path=Path(location)/'app'/'resources'/'codex.exe'
            if location and path.is_file(): return str(path)
        except (OSError,subprocess.SubprocessError): pass
    raise BridgeError('没有找到本机 Codex，请安装并登录 Codex 客户端')

def membership_status():
    try:
        proc=subprocess.run([codex_executable(),'login','status'],capture_output=True,timeout=8,encoding='utf-8',errors='replace',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except (BridgeError,OSError,subprocess.SubprocessError):
        return False,'未检测到可用的 Codex，请在本机安装并登录。'
    output=(proc.stdout+' '+proc.stderr).lower()
    if proc.returncode==0 and 'chatgpt' in output:return True,'已连接当前 Windows 用户的 ChatGPT 登录'
    return False,'请在本机 Codex 使用自己的 ChatGPT 账号登录，然后重新检测。'

def require_membership():
    ok,message=membership_status()
    if not ok:raise BridgeError(message)

def safe_filename(value):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(value)).strip(' .')[:120] or '附件'
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(10)),*(f'LPT{i}' for i in range(10))}:
        name = '_' + name
    return name

def secure_path(path, root):
    path, root = Path(path).absolute(), Path(root).absolute()
    if not path.is_relative_to(root) or not path.resolve().is_relative_to(root.resolve()):
        raise BridgeError('文件不在本次工作目录内')
    for part in [path,*path.parents]:
        if part.is_symlink() or (hasattr(part,'is_junction') and part.is_junction()):
            raise BridgeError('交付路径包含链接')
        if part == root: break
    if path.exists() and path.is_file() and path.stat().st_nlink != 1:
        raise BridgeError('文件有多个硬链接')
    return path

def inventory(directory, root):
    secure_path(directory,root)
    items = {}
    for entry in directory.iterdir():
        secure_path(entry,root)
        if entry.is_file() and entry.stat().st_size <= MAX_FILE:
            with entry.open('rb') as f: items[entry]=hashlib.file_digest(f,'sha256').hexdigest()
    return items

def changed_files(directory,root,before):
    changed=[p for p,h in inventory(directory,root).items() if before.get(p)!=h]
    if len(changed)>100:raise BridgeError('本轮交付文件超过 100 个')
    return changed

@functools.lru_cache(maxsize=1)
def native_project_tools(exe):
    try:
        result=subprocess.run([exe,'-c','windows.sandbox=mxc','sandbox','--include-managed-config','--permission-profile',':workspace','--','cmd.exe','/d','/c','echo','XIAOLONGNIANG_MXC_READY'],capture_output=True,timeout=12,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return result.returncode==0 and result.stdout.strip()==b'XIAOLONGNIANG_MXC_READY'
    except (OSError,subprocess.TimeoutExpired): return False

def launch_options(root,ordinary=False):
    exe = codex_executable()
    args = []
    for flag in ('plugins','apps','computer_use','browser_use','browser_use_external','in_app_browser','hooks','multi_agent','multi_agent_v2','skill_search','image_generation'):
        args.extend(['--disable',flag])
    native=not ordinary and native_project_tools(exe)
    if ordinary: args.extend(['--disable','code_mode_host','--disable','shell_tool','--disable','view_image'])
    else:
        helper = Path(__file__).with_name('file_tools.py')
        interpreter=Path(sys.executable).with_name('python.exe') if os.name=='nt' else Path(sys.executable)
        cmd=json.dumps(str(interpreter),ensure_ascii=False)
        params=json.dumps([str(helper),str(Path(root).absolute())],ensure_ascii=False)
        if not native: args+=['--disable','shell_tool','--disable','code_mode_host']
        args.extend(['-c','mcp_servers.xiaolongniang_project={command='+cmd+',args='+params+',required=true,enabled_tools=["list_files","read_text","deliver_file","prepare_music_card"],tools={list_files={approval_mode="approve"},read_text={approval_mode="approve"},deliver_file={approval_mode="approve"},prepare_music_card={approval_mode="approve"}}}'])
    fs = '{":root"="deny",":minimal"="read",":workspace_roots"={"."="'+('read' if ordinary else 'write')+'"}}'
    for setting in ('default_permissions="xiaolongniang"','permissions={xiaolongniang={filesystem='+fs+',network={enabled=false}}}','web_search="disabled"',
                    'project_doc_max_bytes=0','features.skip_host_skill_discovery=true',
                    'shell_environment_policy.inherit="none"','windows.sandbox="'+('mxc' if native else 'elevated')+'"'):
        args.extend(['-c',setting])
    return args

def invoke(root,prompt,model,effort,thread=None,images=(),ordinary=False,start_inference=None):
    args=[codex_executable(),'-a','never','exec','--ignore-user-config','--ignore-rules','--skip-git-repo-check','--json']
    if ordinary: args+=['--ephemeral']
    args+=launch_options(root,ordinary)
    if effort not in ('','default'): args.extend(['-c','model_reasoning_effort='+json.dumps(effort)])
    if model: args.extend(['-m',model])
    if thread: args.extend(['resume',str(uuid.UUID(thread))])
    for img in images: args.extend(['-i',str(img)])
    args.append('-')
    environment={k:v for k,v in os.environ.items() if k.upper() in {'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA','COMSPEC','USERNAME','USERDOMAIN','HOMEDRIVE','HOMEPATH','CODEX_HOME'}}
    def launch():
        return subprocess.Popen(args,cwd=root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,encoding='utf-8',errors='replace',env=environment,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        proc=start_inference(launch) if start_inference else launch()
    except OSError as exc:
        raise BridgeError('无法创建 Codex 进程，请检查安装与执行权限') from exc
    with proc:
        try:
            stdout,_=proc.communicate(input=prompt,timeout=300 if ordinary else 900)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate()
            raise BridgeError('Codex 已启动，但任务超时') from exc
        except OSError as exc:
            raise BridgeError('Codex 已启动，但通信中断') from exc
    last,usage=None,{}
    for line in stdout.splitlines():
        try: evt=json.loads(line)
        except ValueError: continue
        if evt.get('type')=='thread.started': thread=evt.get('thread_id')
        item=evt.get('item') or {}
        if evt.get('type')=='item.completed' and item.get('type')=='agent_message': last=item.get('text')
        if evt.get('type')=='turn.completed': usage=evt.get('usage') or {}
    if proc.returncode or last is None: raise BridgeError('Codex 未完成本轮，请核对会员登录、模型可用性和 Windows 沙箱设置')
    return dict(text=last,thread_id=thread,usage=usage)

def membership(req,start_inference=None):
    require_membership()
    with tempfile.TemporaryDirectory() as td:
        paths=[]
        for i,image in enumerate(req['images']):
            p=Path(td)/('题图'+str(i)+'.'+image['mime'].split('/')[-1]);p.write_bytes(image['data']);paths.append(p)
        result=invoke(td,req['system']+'\n\n以下为当前会话的数据：\n'+req['user'],req['model'],req['effort'],images=paths,ordinary=True,start_inference=start_inference)
        return {'text':result['text'],**result['usage']}

class CodexRelay:
    def __init__(self, workspace):
        self.root=Path(workspace).absolute()
    def run(self,text,model,effort,thread_id=None,attachments=()):
        out=secure_path(self.root/'交付',self.root);out.mkdir(exist_ok=True)
        before=inventory(out,self.root)
        files=[secure_path(p,self.root) for p in attachments]
        directive='你正在回应管理员的 QQ 私聊。仅处理本工作区授权任务。需要交付文件时，使用 xiaolongniang_project 的 deliver_file 工具真实创建。使用 list_files、read_text 查看本项目附件。最终文字直接回复管理员。'
        prompt=directive+'\n附件：'+json.dumps([str(p.relative_to(self.root)) for p in files],ensure_ascii=False)+'\n管理员消息：\n'+text
        result=invoke(self.root,prompt,model,effort,thread_id,[p for p in files if p.suffix.lower() in {'.png','.jpg','.jpeg','.webp'}])
        result['files']=changed_files(out,self.root,before)
        return result
