import json
import queue
import subprocess
import threading
import time
from urllib.parse import urlsplit
from engine_providers import json_http
from state import protect
from codex_relay import codex_executable,BridgeError

def member_limits():
    proc=subprocess.Popen([codex_executable(),'app-server','--listen','stdio://'],stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8',
                          creationflags=subprocess.CREATE_NO_WINDOW)
    events=queue.Queue()
    def read():
        for line in proc.stdout:
            try: events.put(json.loads(line))
            except ValueError: pass
        events.put({})
    threading.Thread(target=read,daemon=True).start()
    def send(method,params,ident=None):
        obj={'method':method,'params':params}
        if ident: obj['id']=ident
        proc.stdin.write(json.dumps(obj)+'\n');proc.stdin.flush()
    def wait(ident):
        end=time.monotonic()+18
        while time.monotonic()<end:
            msg=events.get(timeout=max(.1,end-time.monotonic()))
            if msg.get('id')==ident and 'result' in msg: return msg['result']
            if not msg or msg.get('id')==ident: break
        raise ValueError('会员额度未返回')
    try:
        send('initialize',{'clientInfo':{'name':'xiaolongniang_console','version':'1.0'},'capabilities':{'experimentalApi':True}},1);wait(1)
        send('initialized',{})
        send('account/rateLimits/read',{'excludeResetCreditDetails':True},2)
        obj=wait(2).get('rateLimits') or {}
        parts=[]
        for period in ('primary','secondary'):
            row=obj.get(period)
            if row and 'usedPercent' in row:
                parts.append(str(row.get('windowDurationMins','?'))+' 分钟窗口已用 '+str(row['usedPercent'])+'%')
        return '，'.join(parts) or '会员服务未提供可显示的额度窗口'
    finally:
        proc.terminate();proc.wait(timeout=5)

def read_quota(store):
    s=store.read()
    try: member=member_limits()
    except (ValueError,OSError,BridgeError,queue.Empty,subprocess.SubprocessError): member='暂时无法读取会员额度'
    api='此 API 服务未配置可查询的余额接口'
    if urlsplit(s['config']['api_base']).hostname=='api.deepseek.com' and s['secrets'].get('api_key'):
        try:
            data=json_http('https://api.deepseek.com/user/balance',None,protect(s['secrets']['api_key'],True))
            api='，'.join(str(i['total_balance'])+' '+str(i['currency']) for i in data['balance_infos'])
        except Exception: api='余额查询失败，请检查 API 密钥或供应商后台'
    return {'member':member,'api':api}
