"""Recognize canonical public media IDs; only fixed public endpoints are queried."""
import json
import re
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def fetch(url,timeout=6):
    req=Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'application/json'})
    with build_opener(NoRedirect()).open(req,timeout=timeout) as res:
        raw=res.read(900001)
        if len(raw)>900000: return {}
        return json.loads(raw)

def public_ids(text):
    """Parse exact public hosts and paths before redacting the surrounding chat."""
    from urllib.parse import urlsplit,parse_qs
    song = None
    video = None
    urls = re.compile(r"https?://[^\s<>，。！？、]+",re.I)
    for match in urls.finditer(text):
        try:
            u=urlsplit(match[0].rstrip(").]）"))
            if u.username or u.password or u.port not in (None,80,443):continue
            host=(u.hostname or '').lower()
        except ValueError:continue
        if host=='music.163.com':
            loc=urlsplit(u.fragment) if u.fragment.startswith('/song') else u
            track=re.fullmatch(r'/song/([0-9]{1,16})/?',loc.path)
            if track:song=('netease',track[1])
            elif loc.path.rstrip('/')=='/song':
                ids=parse_qs(loc.query).get('id',[])
                if len(ids)==1 and re.fullmatch(r'[0-9]{1,16}',ids[0]):song=('netease',ids[0])
        if host=='y.qq.com':
            m=re.fullmatch(r'/(?:n/ryqq(?:_v2)?/)?songDetail/([A-Za-z0-9]{1,32})/?',u.path)
            if m:song=('qqmusic',m[1])
        if host in ('bilibili.com','www.bilibili.com','m.bilibili.com'):
            m=re.fullmatch(r'/video/(BV[A-Za-z0-9]{10})/?',u.path)
            if m:video=m[1]
    plain=urls.sub(' ',text)
    m=re.search(r'\[音乐分享 (163|qq) ([A-Za-z0-9]{1,32})\]',plain)
    if not song and m and (m[1]=='qq' or m[2].isdigit()):song=('qqmusic' if m[1]=='qq' else 'netease',m[2])
    m=re.search(r'(?<![A-Za-z0-9])(BV[A-Za-z0-9]{10})(?![A-Za-z0-9])',plain)
    return song,video or (m[1] if m else None)

def card_ids(raw):
    if isinstance(raw,str):
        if len(raw)>32000:return None,None
        try:raw=json.loads(raw)
        except (ValueError,RecursionError):return None,None
    meta=raw.get('meta') if isinstance(raw,dict) else None
    if not isinstance(meta,dict):return None,None
    for name in ('news','music'):
        item=meta.get(name)
        url=item.get('jumpUrl') if isinstance(item,dict) else None
        if isinstance(url,str) and len(url)<=2048 and re.fullmatch(r'https?://[^\s<>]+',url,re.I):
            ids=public_ids(url)
            if any(ids):return ids
    return None,None

def music_id(text):
    return public_ids(text)[0]

def music_request(text,flags):
    m=re.fullmatch(r'/发歌\s+(网易云(?:音乐)?|QQ音乐)\s+(.{1,180})',text.strip(),re.I)
    if m:
        source='netease' if m[1].startswith('网易云') else 'qqmusic'
        if flags[source]: return source,m[2]

def resolve_song(platform,query):
    from codex_relay import BridgeError
    query=str(query).strip()
    if platform not in ('netease','qqmusic') or not 0<len(query)<=200:raise BridgeError('歌曲或音乐平台无效')
    linked=music_id(query)
    if linked:
        if linked[0]!=platform:raise BridgeError('歌曲链接与所选平台不同')
        query=linked[1]
    if not linked and not re.fullmatch(r'\d{1,16}',query):
        from engine_policy import SENSITIVE
        if SENSITIVE.search(query) or '://' in query or '\n' in query:raise BridgeError('歌曲检索只接受公开曲名和歌手名')
    try:
        if platform=='netease':
            if query.isascii() and query.isdigit():return query,None
            row=fetch('https://music.163.com/api/search/get/web?'+urlencode({'s':query,'type':1,'limit':1}))['result']['songs'][0]
            return str(row['id']),None
        if re.fullmatch(r'\d{1,16}|[0-9A-Za-z]{14}',query):
            field='songid' if query.isdigit() else 'songmid'
            row=fetch('https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg?'+urlencode({field:query,'format':'json'}))['data'][0]
            mid,title,album=row['mid'],row['name'],row['album']['mid']
        else:
            row=fetch('https://c.y.qq.com/soso/fcgi-bin/client_search_cp?'+urlencode({'w':query,'n':1,'format':'json'}))['data']['song']['list'][0]
            mid,title,album=row['songmid'],row['songname'],row['albummid']
        if not re.fullmatch('[0-9a-zA-Z]{1,32}',mid) or not re.fullmatch('[0-9a-zA-Z]{1,32}',album):raise ValueError()
        page='https://y.qq.com/n/ryqq/songDetail/'+mid
        singer='/'.join(i['name'] for i in row['singer'])
        cover='https://y.gtimg.cn/music/photo_new/T002R300x300M000'+album+'.jpg'
        params=dict(format='qq',url=page,jump=page,song=title,singer=singer,cover=cover)
        result=fetch('https://itapi.top/api/QQMusicJSONArk?'+urlencode(params),timeout=20)
        card=result.get('data')
        if not isinstance(card,dict):card=json.loads(result['message'])
        song=card['meta']['music']
        if (card.get('app')!='com.tencent.music.lua' or card.get('view')!='music' or
            not card.get('config',{}).get('token') or (song.get('title'),song.get('desc'),song.get('jumpUrl'),song.get('musicUrl'))!=(title,singer,page,page)):
            raise ValueError()
        return mid,card
    except (OSError,ValueError,KeyError,IndexError,TypeError) as ex:
        raise BridgeError('未取得该曲目的有效音乐卡片，请稍后再试或提供歌曲链接') from ex

def enrich(resources,flags):
    song,video=public_ids(resources) if isinstance(resources,str) else resources
    info={}
    if song and flags[song[0]]:
        source,ident=song;info={'平台':source,'曲目编号':ident}
        try:
            if source=='netease':
                obj=fetch('https://music.163.com/api/song/detail/?'+urlencode({'id':ident,'ids':'['+ident+']'}))['songs'][0]
                info.update(曲名=obj['name'],歌手=[a['name'] for a in obj['artists']])
            else:
                obj=fetch('https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg?'+urlencode({'songmid':ident,'format':'json'}))['data'][0]
                info.update(曲名=obj['name'],歌手=[a['name'] for a in obj['singer']])
        except (OSError,ValueError,IndexError,KeyError,TypeError): pass
    if flags['bili'] and video:
        info={'视频':video}
        try:
            obj=fetch('https://api.bilibili.com/x/web-interface/view?bvid='+video)['data']
            info.update(标题=obj['title'],简介=obj['desc'][:1500],分集=[p['part'] for p in obj['pages'][:12]])
            captions=fetch('https://api.bilibili.com/x/player/wbi/v2?'+urlencode({'bvid':video,'cid':obj['cid']}))['data']['subtitle']['subtitles']
            if captions:
                address=captions[0]['subtitle_url']
                if address.startswith('//'): address='https:'+address
                if re.fullmatch(r'https://(?:aisubtitle\.hdslb\.com|i[0-9]\.hdslb\.com)/[^\s]+',address):
                    info['公开字幕']=' '.join(str(row.get('content','')) for row in fetch(address).get('body',[]))[:8000]
        except (OSError,ValueError,KeyError,TypeError,IndexError): pass
    return info
