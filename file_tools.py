"""Restricted stdio MCP server for the single administrator project selected by the host."""
import base64
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape
from codex_relay import MAX_FILE, safe_filename, secure_path

ROOT=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path.cwd()
PROPS={'path':{'type':'string','description':'文件相对路径，收件/... 或 交付/...'}}

def spec(name,desc,properties,required):
    return dict(name=name,description=desc,inputSchema={'type':'object','properties':properties,'required':required,'additionalProperties':False})

TOOLS=[
    spec('prepare_music_card','为本轮 QQ 回复选一张音乐分享卡片。根据当前请求和对话中的曲名选择平台、歌手与歌曲；最终答复会随卡片交付。',
         {'platform':{'type':'string','enum':['netease','qqmusic']},'query':{'type':'string','description':'歌手与歌名，或曲目链接、ID'}},['platform','query']),
    spec('list_files','列出这个项目的收件与交付文件',{},[]),
    spec('read_text','读取本项目 UTF-8 文本，或 docx 的正文',PROPS,['path']),
    spec('deliver_file','在本次交付目录创建文件。文本格式用 text，已有二进制数据用 base64。docx 或 png 格式会把提供的正文排版为文档或图片。',
         {'name':{'type':'string'},'format':{'type':'string','enum':['text','base64','docx','png']},'content':{'type':'string'}},['name','format','content'])]

def allowed(path):
    rel=Path(path)
    if rel.is_absolute() or rel.drive or '..' in rel.parts or not rel.parts or rel.parts[0] not in ('收件','交付'):
        raise ValueError('文件不在本项目的收件或交付目录内')
    return secure_path(ROOT/rel,ROOT)

def run(name,args):
    if name=='prepare_music_card':
        if args.get('platform') not in ('netease','qqmusic') or not isinstance(args.get('query'),str) or not 0<len(args['query'].strip())<=200:raise ValueError('无效的曲目')
        return {'platform':args['platform'],'query':args['query'].strip()}
    if name=='list_files':
        names=[]
        for folder in ('收件','交付'):
            for base,dirs,files in os.walk(allowed(folder),followlinks=False):
                dirs[:]=[d for d in dirs if not (Path(base)/d).is_symlink() and not (Path(base)/d).is_junction()]
                for f in files:
                    names.append(str(secure_path(Path(base)/f,ROOT).relative_to(ROOT)))
                    if len(names)>=300: return names
        return names
    if name=='read_text':
        p=allowed(args['path'])
        if p.stat().st_size>MAX_FILE: raise ValueError('文件太大')
        if p.suffix.lower()=='.docx':
            from xml.etree import ElementTree as ET
            with zipfile.ZipFile(p) as z:
                if z.getinfo('word/document.xml').file_size>3_000_000: raise ValueError('文档太大')
                root=ET.fromstring(z.read('word/document.xml'))
            return ' '.join(root.itertext())[:45000]
        with p.open('r',encoding='utf-8-sig') as f: return f.read(45000)
    if name!='deliver_file': raise ValueError('未知操作')
    name=safe_filename(args['name'])
    if name!=args['name'] or name.startswith('.') or ':' in name: raise ValueError('文件名无效')
    dest=allowed('交付/'+name)
    fmt=args['format'];content=args['content']
    if not isinstance(content,str) or len(content)>2_000_000: raise ValueError('单个生成文件过大')
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        tmp=Path(td)/'product'
        if fmt=='text': tmp.write_bytes(content.encode())
        elif fmt=='base64': tmp.write_bytes(base64.b64decode(content,validate=True))
        elif fmt=='docx' and dest.suffix.lower()=='.docx':
            with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
                z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
                z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
                paras=''.join('<w:p><w:r><w:t xml:space="preserve">'+escape(line)+'</w:t></w:r></w:p>' for line in content.splitlines())
                z.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+paras+'<w:sectPr/></w:body></w:document>')
        elif fmt=='png' and dest.suffix.lower()=='.png':
            from runtime import answer_image
            tmp=answer_image(Path(td),content)
        else: raise ValueError('格式与文件扩展名不匹配')
        secure_path(dest,ROOT)
        tmp.replace(dest)
    return str(dest.relative_to(ROOT))

def main():
    sys.stdin.reconfigure(encoding='utf-8');sys.stdout.reconfigure(encoding='utf-8')
    for line in sys.stdin:
        try:
            req=json.loads(line)
            if 'id' not in req: continue
            method=req.get('method');params=req.get('params') or {}
            if method=='initialize':
                result={'protocolVersion':params.get('protocolVersion','2024-11-05'),'capabilities':{'tools':{}},'serverInfo':{'name':'xiaolongniang-project','version':'1.0'}}
            elif method=='tools/list': result={'tools':TOOLS}
            elif method=='tools/call':
                try:
                    value=run(params['name'],params.get('arguments',{}))
                    result={'content':[{'type':'text','text':value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)}]}
                except Exception: result={'isError':True,'content':[{'type':'text','text':'文件操作失败，请核对相对路径、文件格式和大小。'}]}
            elif method=='ping': result={}
            else:
                print(json.dumps({'jsonrpc':'2.0','id':req['id'],'error':{'code':-32601,'message':'Method not found'}}),flush=True);continue
            print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':result},ensure_ascii=False),flush=True)
        except (KeyError,ValueError,TypeError): continue

if __name__=='__main__': main()
