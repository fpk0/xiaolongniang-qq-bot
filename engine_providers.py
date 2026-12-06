"""Stateless adapters. Ordinary chat requests contain no tools or machine credentials."""

import base64
import concurrent.futures
import ipaddress
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ProviderError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(base, suffix, local=False):
    base = str(base or "").strip().rstrip("/")
    try:
        info = urlsplit(base)
        host = info.hostname or ""
        _ = info.port
        if any(ord(ch)<=32 or ord(ch)==127 for ch in base):raise ValueError
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = host == "localhost"
        if not host or info.username or info.password or info.query or info.fragment:
            raise ValueError
        if info.scheme not in ("https", "http") or info.scheme == "http" and not is_loopback:
            raise ValueError
        if local and not is_loopback:
            raise ValueError
    except ValueError as exc:
        raise ProviderError("模型地址无效；远程 API 使用 HTTPS，本地模型使用回环地址。") from exc
    return base if base.endswith(suffix) else base + suffix


def json_http(url, payload, key=None, *, extra_headers=None, timeout=100, start_inference=None):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + str(key)
    headers.update(extra_headers or {})
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
                  headers=headers)
    try:
        handlers=[_NoRedirect()]
        host=urlsplit(url).hostname
        try:loopback=ipaddress.ip_address(host).is_loopback
        except ValueError:loopback=host=='localhost'
        if loopback:handlers.append(ProxyHandler({}))
        for value in headers.values():
            if '\r' in value or '\n' in value:raise ProviderError('模型请求头配置无效。')
            value.encode('latin-1')
        opener=build_opener(*handlers)
        if start_inference:start_inference()
        with opener.open(req, timeout=timeout) as res:
            raw = res.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ProviderError("模型响应超出大小限制。")
        return json.loads(raw)
    except HTTPError as exc:
        exc.close()
        raise ProviderError(f"模型服务返回 HTTP {exc.code}，请检查登录、额度、模型或多模态能力。") from None
    except (URLError, OSError, ValueError) as exc:
        raise ProviderError("连接模型失败，或服务返回的数据无效。") from None


def valid_images(items, features):
    result = []
    for item in (items or [])[:5]:
        if not isinstance(item, dict):
            continue
        data = item.get("data")
        if not isinstance(data, bytes) or not 15 <= len(data) <= 5_000_000:
            continue
        sticker = bool(item.get("is_sticker", item.get("sticker", False)))
        if not features.get("sticker_read" if sticker else "image_read", True):
            continue
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif data.startswith((b"GIF87a", b"GIF89a")):
            mime = "image/gif"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            continue
        result.append({"data": data, "mime": mime, "is_sticker": sticker})
        if len(result) == 2:
            break
    return result


def base_url(value):
    base=str(value or '').strip().rstrip('/')
    for suffix in ('/chat/completions','/api/chat','/messages','/responses'):
        if base.endswith(suffix):return base[:-len(suffix)]
    if base in ('https://api.openai.com','https://api.anthropic.com'):return base+'/v1'
    return base

def api_protocol(config):
    protocol=config.get('api_protocol','auto')
    if protocol=='auto':
        if str(config.get('api_base','')).rstrip('/').endswith('/responses'):return 'responses'
        return 'anthropic' if urlsplit(config.get('api_base','')).hostname=='api.anthropic.com' else 'openai'
    return protocol

def anthropic_headers(key):
    return {'anthropic-version':'2023-06-01',**({'x-api-key':key} if key else {})}

def list_models(base,protocol,key=None,local=False,timeout=6):
    suffix='/api/tags' if protocol=='ollama' else '/models'
    url=endpoint(base_url(base),suffix,local)
    headers=anthropic_headers(key) if protocol=='anthropic' else {}
    obj=json_http(url,None,None if protocol=='anthropic' else key,extra_headers=headers,timeout=timeout)
    rows=obj.get('models' if protocol=='ollama' else 'data') if isinstance(obj,dict) else None
    if not isinstance(rows,list):raise ProviderError('此地址没有返回可识别的模型目录，可以手填模型 ID 后测试。')
    field='name' if protocol=='ollama' else 'id'
    return list(dict.fromkeys(row[field] for row in rows if isinstance(row,dict) and isinstance(row.get(field),str) and 0<len(row[field])<=256))

def discover_local(config,local_key=None):
    base=base_url(config.get('local_base'))
    protocol=config.get('local_protocol','auto')
    candidates=[]
    if base:
        for kind in (('ollama','openai') if protocol=='auto' else (protocol,)):
            candidates.append((base,kind))
            if kind=='openai' and not urlsplit(base).path.strip('/'):candidates.append((base+'/v1',kind))
    hint=os.environ.get('OLLAMA_HOST','').strip()
    if hint:
        if '://' not in hint:hint='http://'+hint
        try:
            u=urlsplit(hint);port=u.port or 11434
            if u.hostname in ('127.0.0.1','localhost','::1','0.0.0.0','::'):
                host='[::1]' if ':' in u.hostname else '127.0.0.1'
                candidates.append((f'http://{host}:{port}','ollama'))
        except ValueError:pass
    candidates.extend([('http://127.0.0.1:11434','ollama'),('http://127.0.0.1:1234/v1','openai'),
                       ('http://127.0.0.1:8080/v1','openai'),('http://127.0.0.1:8000/v1','openai')])
    def probe(pair):
        address,kind=pair
        try:models=list_models(address,kind,local_key if address==base else None,True,1.5)
        except (ProviderError,ValueError):return None
        return {'base':address,'protocol':kind,'models':models}
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        found=[item for item in pool.map(probe,dict.fromkeys(candidates)) if item]
    native={c['base']+'/v1' for c in found if c['protocol']=='ollama'}
    return [c for c in found if not (protocol=='auto' and c['protocol']=='openai' and c['base'] in native)]

def local_connection(config,model):
    base=base_url(config.get('local_base'))
    kind=config.get('local_protocol','ollama' if base else 'auto')
    key=config.get('local_key')
    if base and kind!='auto' and model:return base,kind,model,key
    candidates=discover_local(config,key)
    if base:
        candidates=[c for c in candidates if c['base']==base or c['base']==base+'/v1']
    usable=[c for c in candidates if c['models'] and (not model or model in c['models'])]
    if kind!='auto':usable=[c for c in usable if c['protocol']==kind]
    if not usable:raise ProviderError('未找到可用的本地模型。请启动模型服务，在控制台检测并选择地址和模型。')
    if not model and len(usable)>1:raise ProviderError('有多个可用服务，请在控制台选择服务和模型。')
    chosen=usable[0]
    if not model and len(chosen['models'])!=1:raise ProviderError('此服务有多个模型，请在对话卡选择一个。')
    return chosen['base'],chosen['protocol'],model or chosen['models'][0],key if chosen['base']==base else None

def generate(config, request, membership, start_inference=None):
    def infer(url,payload,key=None,**kwargs):
        return json_http(url,payload,key,start_inference=start_inference,**kwargs)

    provider = config.get("provider", "membership")
    if provider == "membership":
        if membership is None:
            raise ProviderError("会员连接尚未配置。")
        return membership(request,start_inference) if start_inference else membership(request)
    effort = request["effort"]
    images = [base64.b64encode(item["data"]).decode("ascii") for item in request["images"]]
    msgs = [{"role": "system", "content": request["system"]}, {"role": "user", "content": request["user"]}]
    model=request["model"].strip()
    if provider=="local":
        local_base,kind,model,local_key=local_connection(config,model)
    if not model:
        raise ProviderError("请在控制台指定模型名称。")
    if provider=='api' and not config.get('api_key') and urlsplit(config.get('api_base') or 'https://api.openai.com').hostname in ('api.openai.com','api.anthropic.com','api.deepseek.com','generativelanguage.googleapis.com'):
        raise ProviderError('请配置该云端服务的 API 密钥。')
    payload = {"model": model, "messages": msgs, "stream": False}
    if provider == "local" and kind=="ollama":
        url = endpoint(local_base, "/api/chat", local=True)
        if images:
            msgs[1]["images"] = images
        payload.update(format="json", options={"num_predict": request["max_output_tokens"]})
        if effort != "default":
            payload["think"] = {"on": True,"off":False,"minimal": "low", "xhigh": "high"}.get(effort, effort)
        data = infer(url, payload,local_key)
        try:
            return {"text": data["message"]["content"], "input_tokens": data.get("prompt_eval_count"),
                    "output_tokens": data.get("eval_count")}
        except (KeyError, TypeError):
            raise ProviderError("本地模型没有返回对话内容。") from None
    if provider not in ('local','api'):raise ProviderError('未知的模型连接方式。')
    if provider=='api' and api_protocol(config)=='responses':
        parts=[{'type':'input_text','text':request['user']}]+[
            {'type':'input_image','image_url':f"data:{item['mime']};base64,{encoded}"} for item,encoded in zip(request['images'],images)]
        body={'model':model,'instructions':request['system'],'input':[{'role':'user','content':parts}],
              'max_output_tokens':request['max_output_tokens'],'store':False}
        if effort!='default':body['reasoning']={'effort':effort}
        data=infer(endpoint(base_url(config['api_base']),'/responses'),body,config.get('api_key'))
        try:
            answer=''.join(part['text'] for row in data['output'] if row.get('type')=='message' for part in row['content'] if part.get('type')=='output_text')
            if not answer:raise ValueError
            usage=data.get('usage') or {}
            return {'text':answer,'input_tokens':usage.get('input_tokens'),'output_tokens':usage.get('output_tokens')}
        except (KeyError,TypeError,AttributeError,ValueError):raise ProviderError('Responses 接口没有返回文本。') from None
    if provider=='api' and api_protocol(config)=='anthropic':
        content=[{'type':'text','text':request['user']}]+[
            {'type':'image','source':{'type':'base64','media_type':item['mime'],'data':encoded}}
            for item,encoded in zip(request['images'],images)]
        body={'model':model,'max_tokens':request['max_output_tokens'],'system':request['system'],
              'messages':[{'role':'user','content':content}]}
        data=infer(endpoint(base_url(config['api_base']),'/messages'),body,extra_headers=anthropic_headers(config.get('api_key')))
        try:
            answer=''.join(block['text'] for block in data['content'] if block.get('type')=='text')
            if not answer:raise ValueError
            usage=data.get('usage') or {}
            return {'text':answer,'input_tokens':usage.get('input_tokens'),'output_tokens':usage.get('output_tokens')}
        except (KeyError,AttributeError,TypeError,ValueError):
            raise ProviderError('Claude 未返回文本，请检查模型和输入类型。') from None
    base=local_base if provider=='local' else base_url(config.get('api_base') or 'https://api.openai.com/v1')
    url=endpoint(base,'/chat/completions',provider=='local')
    if images:
        msgs[1]["content"] = [{"type": "text", "text": request["user"]}] + [
            {"type": "image_url", "image_url": {"url": f"data:{item['mime']};base64,{b64}"}}
            for item, b64 in zip(request["images"], images)]
    if provider=="api" and effort != "default":
        payload["reasoning_effort"] = effort
    token_key = "max_completion_tokens" if urlsplit(url).hostname == "api.openai.com" else "max_tokens"
    payload[token_key] = request["max_output_tokens"]
    data = infer(url, payload, local_key if provider=="local" else config.get("api_key"))
    try:
        u = data.get("usage") or {}
        answer=data["choices"][0]["message"]["content"]
        if not isinstance(answer,str) or not answer.strip():raise ProviderError("模型未返回文本，请检查所选模型是否支持聊天。")
        return {"text": answer,
                "input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("API 没有返回对话内容。") from None
