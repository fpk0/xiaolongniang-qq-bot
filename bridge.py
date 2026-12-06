"""Authenticated OneBot v11 HTTP transport for a locally signed-in QQ account."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import stat
import uuid
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from codex_relay import BridgeError, MAX_FILE, safe_filename, secure_path


def verify_event(body: bytes, signature: str, secret: str) -> bool:
    if not secret or not isinstance(signature, str) or not re.fullmatch(r"sha1=[0-9a-fA-F]{40}", signature):
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha1).hexdigest()
    return hmac.compare_digest(signature.lower(), "sha1=" + digest)


def _account(value):
    value = str(value or "")
    return value if re.fullmatch(r"[1-9][0-9]{3,15}", value) else ""


def normalize_event(payload: dict, bot_qq: str):
    """Call only after verifying the signature over the original bytes."""
    if not isinstance(payload, dict) or payload.get("post_type") != "message":
        return None
    scope = payload.get("message_type")
    bot_id, user, group = map(_account, (payload.get("self_id"), payload.get("user_id"), payload.get("group_id")))
    if not bot_id or bot_id != str(bot_qq) or not user or user == bot_id:
        return None
    if scope not in ("group", "private") or (scope == "group" and not group):
        return None
    if payload.get("anonymous") or payload.get("sub_type") == "anonymous":
        return None
    sender = payload.get("sender") or {}
    if not isinstance(sender, dict) or (sender.get("user_id") is not None and str(sender["user_id"]) != user):
        return None
    mid = str(payload.get("message_id") if payload.get("message_id") is not None else "")
    if not re.fullmatch(r"-?[0-9]{1,20}", mid):
        return None
    segments = payload.get("message")
    if not isinstance(segments, list):
        # CQ strings can contain escaped tags. Require structured segments so a
        # quoted @ or a literal [CQ:at,...] never grants command authority.
        return None
    text, media, mentioned, reply_id = [], [], False, ""
    cards=[]
    has_json_card=False
    for i, seg in enumerate(segments):
        if not isinstance(seg, dict) or not isinstance(seg.get("data"), dict):
            continue
        kind, data = seg.get("type"), seg["data"]
        if kind == "text":
            part=str(data.get("text", ""))
            text.append(part)
            if '://' in part or 'BV' in part:
                from shares import public_ids
                ids=public_ids(part)
                if any(ids):cards.append(ids)
        elif kind == "at" and str(data.get("qq")) == bot_id:
            mentioned = True
        elif kind == "reply":
            reply_id = str(data.get("id", ""))
        elif kind in ("image", "file", "video", "record", "mface"):
            ident = str(data.get("file_id") or data.get("file") or data.get("emoji_id") or "")
            name = str(data.get("file_name") or data.get("name") or data.get("file") or kind)
            media.append({"type": kind, "name": safe_filename(name), "id": ident, "url": str(data.get("url") or ""),
                          "message_id": mid, "index": i, "sticker": kind == "mface" or str(data.get("sub_type", "0")) not in ("", "0")})
        elif kind == "face":
            text.append("[QQ表情 " + str(data.get("id", "")) + "]")
        elif kind in ("json", "share", "music"):
            # Shared cards remain untrusted content, and are never interpreted
            # as rich actions or as an authority claim.
            if kind == "share":
                text.append(str(data.get("title", "")) + " " + str(data.get("url", "")))
            elif kind == "music":
                text.append("[音乐分享 " + str(data.get("type", "")) + " " + str(data.get("id", "")) + "]")
            else:
                from shares import card_ids
                has_json_card=True
                ids=card_ids(data.get('data'))
                if any(ids):cards.append(ids)
    return {"public_cards":cards,"has_json_card":has_json_card,"scope": scope, "user_id": user, "group_id": group if scope == "group" else "",
            "target_id": group if scope == "group" else user, "name": str(sender.get("card") or sender.get("nickname") or user),
            "message_id": mid, "mentioned": mentioned, "text": "".join(text), "media": media, "reply_id": reply_id,
            "time": payload.get("time"), "sub_type": payload.get("sub_type", ""), "segments": segments}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read_limited(stream, limit):
    value = stream.read(limit + 1)
    if len(value) > limit:
        raise BridgeError("文件或协议数据超出本次传输上限")
    return value


def _cdn(url):
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    domains = ("qpic.cn", "qlogo.cn", "gchat.qpic.cn", "multimedia.nt.qq.com.cn",
               "multimedia.nt.qq.com", "grouptalk.c2c.qq.com", "c2cpicdw.qpic.cn", "c2c.qq.com", "gchatpic_new.qq.com")
    return p.scheme in ("http", "https") and p.port in (None, 80, 443) and not (p.username or p.password) and any(
        host == d or host.endswith("." + d) for d in domains)


class OneBot:
    def __init__(self, endpoint, token, bot_qq, admin_qq, delivery="admin_only", cache_dir=None):
        p = urlsplit(str(endpoint))
        if (p.scheme != "http" or p.hostname not in ("127.0.0.1", "::1", "localhost") or p.username
                or p.password or p.query or p.fragment or p.path not in ("", "/")):
            raise BridgeError("QQ 协议端必须是本机 HTTP 地址，例如 http://127.0.0.1:3000")
        if not token or not _account(bot_qq) or not _account(admin_qq):
            raise BridgeError("先填写 QQ 号、管理员号和 QQ 协议端令牌")
        if delivery not in ("off", "admin_only", "live"):
            raise BridgeError("无效的发送策略")
        self.endpoint, self.token = endpoint.rstrip("/"), token
        self.bot_qq, self.admin_qq, self.delivery = str(bot_qq), str(admin_qq), delivery
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None
        self.http = build_opener(ProxyHandler({}), _NoRedirect())

    def _call(self, action, params, *, limit=2_000_000):
        req = Request(self.endpoint + "/" + action, json.dumps(params, ensure_ascii=False).encode(),
                      {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}, method="POST")
        try:
            with self.http.open(req, timeout=35) as response:
                data = json.loads(_read_limited(response, limit))
        except (HTTPError, URLError, TimeoutError, ValueError, OSError):
            raise BridgeError(f"QQ 协议请求 {action} 失败，请检查端口、服务和令牌。") from None
        if not isinstance(data, dict) or data.get("retcode") != 0 or data.get("status") != "ok":
            raise BridgeError(f"QQ 协议端未执行 {action}，请核对该版本是否支持此功能。")
        return data["data"] if data.get("data") is not None else {}

    def identity(self):
        ident = str(self._call("get_login_info", {}).get("user_id") or "")
        if ident != self.bot_qq:
            raise BridgeError("QQ 协议端登录账号与控制台机器人 QQ 不符")
        return ident

    def group_name(self, group_id):
        self.identity()
        return str(self._call("get_group_info", {"group_id": int(group_id)}).get("group_name") or "")

    def _gate(self, scope, target):
        if not _account(target) or scope not in ("group", "private"):
            raise BridgeError("无效的 QQ 会话")
        if self.delivery == "off" or (self.delivery == "admin_only" and (scope != "private" or str(target) != self.admin_qq)):
            raise BridgeError("当前发送策略已拦截此目标")
        self.identity()

    def _send(self, scope, target_id, segments):
        self._gate(scope, target_id)
        key = "group_id" if scope == "group" else "user_id"
        return self._call("send_" + scope + "_msg", {key: int(target_id), "message": segments})

    def send_text(self, scope, target_id, text):
        if not isinstance(text, str):
            raise BridgeError("文字消息格式无效")
        # Splitting at code-point boundaries preserves every character. Literal
        # CQ syntax stays text even when the model writes a complete CQ tag.
        sent = []
        for i in range(0, len(text), 2000):
            sent.append(self._send(scope, target_id, [{"type": "text", "data": {"text": text[i:i+2000]}}]))
        return sent

    def send_file(self, scope, target_id, path, image=False):
        self._gate(scope, target_id)
        path = Path(path)
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_FILE:
            raise BridgeError("文件无法读取或超过 32 MiB")
        if image:
            # QQ receives an image segment. QQ clients can recompress the preview.
            data = "base64://" + base64.b64encode(path.read_bytes()).decode("ascii")
            return self._send(scope, target_id, [{"type": "image", "data": {"file": data}}])
        key = "group_id" if scope == "group" else "user_id"
        return self._call("upload_" + scope + "_file", {key: int(target_id), "file": str(path.resolve()), "name": path.name})

    def send_voice(self,scope,target_id,path):
        data=Path(path).read_bytes()
        if not 0<len(data)<=6*1024*1024:raise BridgeError('语音文件无效')
        return self._send(scope,target_id,[{'type':'record','data':{'file':'base64://'+base64.b64encode(data).decode('ascii')}}])

    def send_music(self, scope, target_id, platform, track_id):
        platform = {"netease": "163", "qqmusic": "qq"}.get(platform, platform)
        if platform not in ("qq", "163") or not re.fullmatch(r"[A-Za-z0-9]{1,64}", str(track_id)):
            raise BridgeError("歌曲 ID 或平台无效")
        return self._send(scope, target_id, [{"type": "music", "data": {"type": platform, "id": str(track_id)}}])

    def send_song(self,scope,target,platform,query):
        from shares import resolve_song
        self._gate(scope,target)
        ident,card=resolve_song(platform,query)
        return self.send_prepared_song(scope,target,platform,ident,card)

    def send_prepared_song(self,scope,target,platform,ident,card):
        if card is not None:
            return self._send(scope,target,[{'type':'json','data':{'data':json.dumps(card,ensure_ascii=False)}}])
        return self.send_music(scope,target,platform,ident)

    def send_codex_text(self,scope,target,text):
        if len(text)<=2000:
            return self._send(scope,target,[{'type':'text','data':{'text':text}}])
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'Codex 回复.txt';path.write_bytes(text.encode('utf-8'))
            return self.send_file(scope,target,path)

    def react(self, group_id, message_id, emoji_id):
        self._gate("group", group_id)
        return self._call("set_msg_emoji_like", {"message_id": int(message_id), "emoji_id": str(emoji_id), "set": True})

    def poke(self, scope, target_id, user_id):
        self._gate(scope, target_id)
        if not _account(user_id) or (scope == "private" and str(target_id) != str(user_id)):
            raise BridgeError("拍一拍对象无效")
        params = {"user_id": int(user_id)}
        if scope == "group":
            params["group_id"] = int(target_id)
        return self._call("group_poke" if scope == "group" else "friend_poke", params)

    def checkin(self, group_id):
        self._gate("group", group_id)
        return self._call("send_group_sign", {"group_id": int(group_id)})

    def fetch_media(self, item, directory):
        self.identity()
        kind, ident = item.get("type"), str(item.get("id", ""))
        content, name = None, safe_filename(item.get("name") or "附件")
        url = str(item.get("url") or "")
        if url and _cdn(url):
            try:
                with self.http.open(Request(url, headers={"User-Agent": "Xiaolongniang/1.0"}), timeout=25) as response:
                    content = _read_limited(response, MAX_FILE)
            except (URLError, HTTPError, TimeoutError, OSError):
                pass
        if content is None:
            # Do not send a user-provided filesystem path or URL to an adapter's
            # get_file endpoint. Its return path must originate from a lookup.
            if not re.fullmatch(r"[A-Za-z0-9_+=.%\-]{1,1024}", ident) or ".." in ident or "%" in ident:
                raise BridgeError("此附件没有可用的 QQ 资源 ID 或受支持的 QQ 图片地址")
            data = self._call("get_image" if kind in ("image", "mface") else "get_file",
                              {"file": ident, "file_id": ident}, limit=MAX_FILE * 2)
            if data.get("base64"):
                try:
                    content = base64.b64decode(data["base64"], validate=True)
                except ValueError:
                    raise BridgeError("协议端提供了无效的附件数据") from None
            elif data.get("file") and self.cache_dir:
                src = Path(str(data["file"]))
                if (not src.is_absolute() or PureWindowsPath(str(src)).drive.startswith("\\\\")
                        or src.is_symlink() or not src.is_file() or not stat.S_ISREG(src.stat().st_mode)):
                    raise BridgeError("协议端没有提供可读的本地缓存文件")
                secure_path(src,self.cache_dir)
                with src.open("rb") as stream:
                    content = _read_limited(stream, MAX_FILE)
            elif _cdn(str(data.get("url") or "")):
                with self.http.open(data["url"], timeout=25) as stream:
                    content = _read_limited(stream, MAX_FILE)
            if data.get("file_name"):
                name = safe_filename(data["file_name"])
        if content is None or len(content) > MAX_FILE:
            raise BridgeError("附件已过期、不可读或超过 32 MiB")
        # NapCat sometimes reports an opaque filename without an extension.
        if kind in ("image", "mface"):
            extension = _image_extension(content)
            if not extension:
                raise BridgeError("此图片的编码暂不支持")
            if Path(name).suffix.lower() not in (extension, ".jpeg" if extension == ".jpg" else extension):
                name += extension
        folder = Path(directory) / uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=False)
        dest = folder / name
        with dest.open("xb") as stream:
            stream.write(content)
        return dest


def _image_extension(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return ""
