"""Offline QQ math typesetting. Model text is data, including around MathML."""
import base64
import json
import time
from urllib.request import build_opener,ProxyHandler
import html
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

from codex_relay import BridgeError

from latex2mathml.converter import convert
from PIL import Image

MATH_PROMPT=r"""任何模式下解数学题都按手机阅读习惯排版。中文解释用短段落，按需要分步并写清答案。公式用 \( … \) 或单独一行的 \[ … \]，分数用 \frac，根式用 \sqrt，方程组用 cases。仅最终编号和答案时就只列编号与答案。不要把题解包进代码围栏。非数学聊天照常回答，用户明确索要源码时保留代码。"""

FENCE=re.compile(r'\x60{3}(?P<lang>[\w+-]*)[ \t]*\r?\n(?P<body>.*?)\x60{3}',re.S)
TOKEN=re.compile(r'\\\[(?P<display>.*?)\\\]|\\\((?P<inline>.*?)\\\)|\$\$(?P<double>.*?)\$\$|(?<!\\)\$(?P<single>[^\s$](?:[^$\n]*?[^\s$])?)\$(?!\d)|(?P<env>\\begin\{(?P<kind>cases|aligned|align\*?|matrix|pmatrix|bmatrix|array|gathered)\}.*?\\end\{(?P=kind)\})',re.S)
BARE=re.compile(r'\\(?:d?frac|tfrac|sqrt|sum|int|lim|times|cdot|pm|alpha|beta|theta|pi|infty|leq?|geq?|sin|cos|log)\b|[A-Za-z0-9][_^](?:\{|[0-9])')
TAGS=set('math mrow mi mn mo mtext mspace mfrac msqrt mroot msub msup msubsup munder mover munderover mtable mtr mtd mfenced menclose mstyle mpadded mphantom mmultiscripts mprescripts none'.split())
ATTRS=set('display displaystyle mathvariant stretchy fence separator form accent accentunder columnalign rowalign columnspacing rowspacing linethickness lspace rspace notation'.split())
SUP=str.maketrans('0123456789+-()n','⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾ⁿ')
SUB=str.maketrans('0123456789+-()','₀₁₂₃₄₅₆₇₈₉₊₋₍₎')

def split_content(text):
    def normal(value):
        def plain(chunk):
            # Some providers omit math delimiters. Keep surrounding Chinese prose outside the formula.
            for part in re.split(r'([\u3400-\u9fff，。；：！？\n]+)',chunk):
                if part:yield ('inline' if BARE.search(part) else 'text'),part
        pos=0
        for m in TOKEN.finditer(value):
            yield from plain(value[pos:m.start()])
            k=next(k for k in ('display','inline','double','single','env') if m[k] is not None)
            yield ('block' if k in ('display','double','env') else 'inline'),m[k]
            pos=m.end()
        yield from plain(value[pos:])
    pos=0
    for m in FENCE.finditer(text):
        yield from normal(text[pos:m.start()])
        if m['lang'].lower() in ('markdown','md') or (not m['lang'] and TOKEN.search(m['body'])):
            yield from normal(m['body'])
        elif m['lang'].lower() in ('latex','tex','math'):
            body=m['body'].strip()
            if TOKEN.fullmatch(body):yield from normal(body)
            else:yield 'block',body
        else:yield 'code',m.group()
        pos=m.end()
    yield from normal(text[pos:])

def script_text(value,superior):
    glyphs='0123456789+-()n' if superior else '0123456789+-()'
    if value and all(c in glyphs for c in value):return value.translate(SUP if superior else SUB)
    return (' 的（'+value+'）次方' if superior else '₍'+value+'₎')

def linear(node):
    tag=node.tag;parts=[linear(child) for child in node]
    if tag=='mfrac' and len(parts)==2:
        def operand(x):return x if re.fullmatch(r'[\w.²³⁴⁵⁶⁷⁸⁹]+',x) else '（'+x+'）'
        return operand(parts[0])+' / '+operand(parts[1])
    if tag=='msqrt':return '√（'+''.join(parts)+'）'
    if tag=='mroot' and len(parts)==2:return '（'+parts[0]+'）的'+parts[1]+'次方根'
    if tag in ('msup','msub','msubsup') and parts:
        return parts[0]+''.join(script_text(v,tag=='msup' or i==2) for i,v in enumerate(parts[1:],1))
    if tag=='mtable':return '\n'.join(parts)
    if tag=='mtr':return '  '.join(parts)
    if tag in ('mover','munder','munderover') and parts:
        return parts[0]+''.join(('（上方 ' if tag=='mover' or i==2 else '（下方 ')+v+'）' for i,v in enumerate(parts[1:],1))
    return (node.text or '')+''.join(parts)

def formula(source,block):
    # Use a real matrix for alignment in converters that otherwise treat '&' as a glyph.
    source=re.sub(r'\\begin\{(?:aligned|align\*?)\}',lambda _:r'\begin{array}{rl}',source.strip())
    source=re.sub(r'\\end\{(?:aligned|align\*?)\}',lambda _:r'\end{array}',source)
    if len(source)>9000 or re.search(r'\\(?:def|gdef|newcommand|renewcommand|href|url|style|input|include|html\w+)\b',source):
        raise ValueError('不支持的公式指令')
    raw=convert(source,display='block' if block else 'inline')
    # Some versions emit literal comparison operators in leaf text.
    raw=re.sub(r'(<(?:mi|mo|mtext)>)<(?=</)',r'\1&lt;',raw)
    raw=re.sub(r'&(?!#(?:x[\da-fA-F]+|\d+);|(?:amp|lt|gt|apos|quot);)','&amp;',raw)
    node=ET.fromstring(raw)
    for el in node.iter():
        el.tag=el.tag.split('}')[-1]
        if el.tag not in TAGS:raise ValueError('未知公式元素')
        el.attrib={k:v for k,v in el.attrib.items() if k in ATTRS and len(v)<100}
        if re.search(r'\\[a-zA-Z]+',el.text or ''):raise ValueError('未识别的公式')
    node.set('xmlns','http://www.w3.org/1998/Math/MathML')
    return ET.tostring(node,encoding='unicode',short_empty_elements=False),linear(node)

class Typeset:
    def __init__(self,text):
        markup=[];readable=[];self.has_math=False;self.invalid=False
        for kind,value in split_content(text):
            if kind in ('inline','block'):
                self.has_math=True
                try:
                    xml,simple=formula(value,kind=='block')
                    cls='block' if kind=='block' else 'inline'
                    markup.append('<span class="'+cls+'">'+xml+'</span>')
                    readable.append(('\n'+simple+'\n') if kind=='block' else simple)
                except Exception:
                    self.invalid=True
                    markup.append('<span>〔此处公式需要重新排版〕</span>');readable.append('〔此处公式需要重新排版〕')
            else:
                readable.append(value)
                if kind=='text':
                    value=re.sub(r'(?m)^#{1,6}\s+','',value)
                    value=re.sub(r'\*\*([^*\n]+)\*\*',r'\1',value)
                markup.append(html.escape(value))
        self.markup=''.join(markup).replace('\n<span class="block">','<span class="block">')
        self.readable=''.join(readable)

    def image(self,folder):
        browser=next((Path(os.environ.get(k,''))/'Microsoft/Edge/Application/msedge.exe' for k in ('ProgramFiles(x86)','ProgramFiles','LOCALAPPDATA') if (Path(os.environ.get(k,''))/'Microsoft/Edge/Application/msedge.exe').is_file()),None)
        if not browser:raise BridgeError('缺少 Edge 公式排版引擎')
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            src=Path(tmp)/'page.html'
            src.write_text(HTML.replace('@@ANSWER@@',self.markup),encoding='utf-8')
            profile=Path(tmp)/'edge'
            args=[str(browser),'--headless','--disable-gpu','--disable-extensions','--disable-background-networking','--no-first-run','--no-default-browser-check','--hide-scrollbars','--force-device-scale-factor=1','--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','--user-data-dir='+str(profile),src.as_uri()]
            sock=None
            proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:
                import websocket
                opener=build_opener(ProxyHandler({}));target=None
                deadline=time.monotonic()+15
                while time.monotonic()<deadline and target is None:
                    try:
                        port=int((profile/'DevToolsActivePort').read_text().splitlines()[0])
                        with opener.open(f'http://127.0.0.1:{port}/json/list',timeout=2) as res:
                            target=next((t for t in json.load(res) if t.get('type')=='page' and t['url']==src.as_uri()),None)
                    except (OSError,IndexError,ValueError):pass
                    if target is None:time.sleep(.08)
                if not target:raise BridgeError('公式渲染页面启动失败')
                sock=websocket.create_connection(target['webSocketDebuggerUrl'],suppress_origin=True,timeout=8,http_no_proxy=['127.0.0.1','localhost'])
                seq=0
                def call(method,params=None):
                    nonlocal seq
                    seq+=1;sock.send(json.dumps({'id':seq,'method':method,'params':params or {}}))
                    while True:
                        m=json.loads(sock.recv())
                        if m.get('id')==seq:
                            if 'error' in m:raise BridgeError('公式截取失败')
                            return m['result']
                call('Emulation.setDeviceMetricsOverride',dict(width=840,height=900,deviceScaleFactor=1,mobile=False))
                deadline=time.monotonic()+6
                while True:
                    ready=call('Runtime.evaluate',{'expression':"document.readyState==='complete' && !!document.querySelector('footer')",'returnByValue':True})
                    if ready.get('result',{}).get('value'):break
                    if time.monotonic()>deadline:raise BridgeError('公式页面尚未就绪')
                    time.sleep(.05)
                expression="(async()=>{await document.fonts.ready;for(const m of document.querySelectorAll('math')){m.style.fontSize='';const w=Math.max(m.getBoundingClientRect().width,m.scrollWidth);if(w>760)m.style.fontSize=(33*760/w)+'px'}return Math.ceil(document.querySelector('footer').getBoundingClientRect().bottom)})()"
                result=call('Runtime.evaluate',dict(expression=expression,awaitPromise=True,returnByValue=True))
                height=result['result'].get('value')
                if not isinstance(height,int) or not 40<=height<=14000:raise BridgeError('题解图片尺寸超限')
                data=call('Page.captureScreenshot',dict(format='png',captureBeyondViewport=True,clip=dict(x=0,y=0,width=840,height=height,scale=1)))['data']
                dest=Path(folder)/'题解.png';dest.write_bytes(base64.b64decode(data,validate=True))
                with Image.open(dest) as img:
                    if img.size!=(840,height):raise BridgeError('公式题解图片不完整')
                return dest
            except Exception as ex:
                raise BridgeError('本机公式排版未完成') from ex
            finally:
                if sock:
                    try:sock.send(json.dumps({'id':999999,'method':'Browser.close'}));sock.close(timeout=.3)
                    except Exception:pass
                try:proc.wait(timeout=3)
                except subprocess.TimeoutExpired:proc.terminate()

HTML='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'none'">
<style>*{box-sizing:border-box}body{margin:0;background:white;color:#222a42;font:30px/1.55 "Microsoft YaHei","Segoe UI",sans-serif}header{border-top:8px solid #899cd9;padding:24px 36px 8px;font-size:19px;color:#57688b}main{padding:8px 36px 26px;white-space:pre-wrap;overflow-wrap:anywhere}.block{display:block;margin:12px auto;text-align:center}.inline{display:inline-block;max-width:100%;vertical-align:baseline}math{font-family:"Cambria Math",math;font-size:1.10em}.block math{margin:auto}footer{height:2px;background:#b7c5e7}</style>
<header>小龙娘　/　题解</header><main>@@ANSWER@@</main><footer></footer></html>'''
