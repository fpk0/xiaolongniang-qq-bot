"""Offline regression suite. All identities, tokens and media are temporary fixtures."""
import concurrent.futures
import contextlib
import io
import json
import threading
from urllib.request import Request,urlopen
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PIL import Image
import server, bridge, codex_relay, codex_session, engine_policy, file_tools, runtime, shares, state

class RobotTests(unittest.TestCase):
    def setUp(self):
        self.stack=contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.store=state.Store(self.tmp)
        self.stack.callback(self.store.db.close)
        self.admin,self.bot_id,self.group,self.a,self.b=map(str,range(80001,80006))
        self.key='group:'+self.group
        self.token=secrets.token_urlsafe(22)
        state.configure(self.store,dict(admin=self.admin,bot=self.bot_id,api_key=self.token,delivery='live',confirm='开启已选会话'))
        state.set_scope(self.store,self.key,{'enabled':True,'mode':'study','features':{'netease':True,'qqmusic':True,'bili':True}})
        self.stack.enter_context(patch('runtime.get_catalog',return_value={}))
        self.bot=runtime.Runtime(self.store)
        self.adapter=Mock()
        self.stack.enter_context(patch('runtime.get_bridge',return_value=self.adapter))
        def media(item,folder):
            p=folder/(item['id']+'.png')
            Image.new('RGB',(8,8),'red' if item['id']=='first' else 'blue').save(p)
            return p
        self.adapter.fetch_media.side_effect=media
        self.model=Mock()
        def fake_generate(cfg,req,member,start):
            start()
            return self.model(cfg,req,member)
        self.stack.enter_context(patch('runtime.generate',side_effect=fake_generate))
        self.model.return_value={'text':json.dumps({'reply':'答案是 123456'}),'input_tokens':13,'output_tokens':3}
        self.i=0

    def event(self,text='',who=None,mention=False,image=None,sticker=False,reply=None,private=False):
        self.i+=1
        segments=[{'type':'text','data':{'text':text}}]
        if mention:segments.append({'type':'at','data':{'qq':self.bot_id}})
        if image:segments.append({'type':'image','data':{'file':image,'sub_type':int(sticker)}})
        if reply:segments.append({'type':'reply','data':{'id':reply}})
        who=who or self.a
        return bridge.normalize_event(dict(post_type='message',self_id=self.bot_id,user_id=who,group_id=self.group,
            message_type='private' if private else 'group',sender={'user_id':who},message_id=self.i,message=segments),self.bot_id)

    def send(self,*a,**kw):
        e=self.event(*a,**kw)
        self.bot.handle(e,self.store.read())
        return e['message_id']

    def test_numeric_and_private_input_output(self):
        for number in ('123456','13'+'0'*9,'123456789012345678'):
            line='求解 '+number+' + 7'
            self.model.return_value['text']=json.dumps({'reply':'答案是 '+number})
            self.send(line,mention=True)
            self.assertIn(line,self.model.call_args.args[1]['user'])
            self.assertEqual(self.adapter.send_text.call_args.args[-1],'答案是 '+number)
        for secret in ('电话：13'+'0'*9,'身份证号：123456789012345678','QQ号是123456','验证码 123456'):
            self.adapter.reset_mock()
            self.model.return_value['text']=json.dumps({'reply':secret})
            self.send(secret,mention=True)
            self.assertNotIn(secret,self.model.call_args.args[1]['user'])
            self.adapter.send_text.assert_not_called()
        n=self.model.call_count
        with self.assertRaises(codex_relay.BridgeError):self.send(self.token,mention=True)
        self.assertEqual(n,self.model.call_count)
        self.model.return_value['text']=json.dumps({'reply':self.token})
        with self.assertRaises(codex_relay.BridgeError):self.send('测试',mention=True)

    def test_shares_and_song_billing(self):
        cases=[('https://music.163.com/#/song?id=12345678','12345678'),
               ('https://y.qq.com/n/ryqq/songDetail/AbCd1234567890','AbCd1234567890'),
               ('https://www.bilibili.com/video/BVabc1234567/','BVabc1234567'),('BVabc1234567','BVabc1234567')]
        for url,ident in cases:
            with patch('shares.fetch',return_value={}) as get:
                self.send('附言不许外发 '+url,mention=True)
                self.assertTrue(get.called)
                endpoint=get.call_args.args[0]
                self.assertIn(ident,endpoint)
                self.assertNotIn('附言',endpoint)
                from urllib.parse import unquote
                self.assertNotIn('附言',unquote(endpoint))
            self.assertIn(ident,self.model.call_args.args[1]['user'])
        self.assertEqual(shares.public_ids('https://sample.invalid/video/BVabc1234567'),(None,None))
        before=self.store.read()['usage']
        self.model.reset_mock()
        with patch('shares.resolve_song',return_value=('10',None)) as lookup:
            self.send('/发歌 网易云 测试歌曲')
            lookup.assert_not_called()
            self.send('/发歌 网易云 测试歌曲',mention=True)
            lookup.assert_called_once_with('netease','测试歌曲')
        self.model.assert_not_called()
        self.assertEqual(before,self.store.read()['usage'])

    def test_study_images_and_triggers(self):
        self.send('晚上去吃饭吗？')
        first=self.send(image='first')
        self.send(image='sticker',sticker=True)
        self.model.assert_not_called()
        self.adapter.fetch_media.assert_not_called()
        self.assertFalse(self.store.read()['usage'])
        self.send(mention=True)
        self.assertEqual(self.adapter.fetch_media.call_args.args[0]['id'],'first')
        self.assertNotIn('晚上去吃饭',self.model.call_args.args[1]['user'])
        self.send(mention=True,who=self.b)
        self.assertFalse(self.model.call_args.args[1]['images'])
        self.send(image='second',who=self.b)
        self.send(reply=first,who=self.b)
        self.assertEqual(self.adapter.fetch_media.call_args.args[0]['id'],'first')
        n=self.model.call_count
        self.send('求解 x+1=4')
        self.send('补充条件 x > 0')
        self.assertEqual(self.model.call_count,n+2)

    def test_limits_and_midnight(self):
        state.set_scope(self.store,self.key,{'daily':2})
        cfg=self.store.read()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            days=list(pool.map(lambda _:self.bot.reserve(cfg,self.key,2),range(12)))
        self.assertEqual(sum(bool(x) for x in days),2)
        state.configure(self.store,{'daily':1})
        state.set_scope(self.store,self.key,{'daily':9})
        with patch('runtime.today',return_value='day-a') as date:
            def complete(*_):
                date.return_value='day-b'
                return {'text':json.dumps({'reply':'完成'}),'input_tokens':11,'output_tokens':5}
            self.model.side_effect=complete
            self.send('计算 1+1')
            self.assertEqual(self.adapter.send_text.call_args.args[-1],'完成')
            usage=self.store.read()['usage']
            self.assertNotIn('day-b',usage)
            self.assertEqual((usage['day-a']['requests'],usage['day-a']['input'],usage['day-a']['output']),(1,11,5))
            cfg=self.store.read()
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                bookings=list(pool.map(lambda i:self.bot.reserve(cfg,str(i),9),range(12)))
            self.assertEqual(sum(bool(x) for x in bookings),1)

    def test_codex_workspace_and_delivery(self):
        admin_key='private:'+self.admin
        self.bot.set_relay(True,admin_key,self.store.read())
        with self.store.edit() as s:s['relay_thread']='previous-thread'
        legacy=self.tmp/'projects'/self.admin/self.bot_id
        (legacy/'收件').mkdir(parents=True)
        (legacy/'收件'/'old.txt').write_text('旧文件',encoding='utf8')
        out=legacy/'交付'
        out.mkdir()
        for i in range(101):(out/str(i)).write_text(str(i))
        worker=Mock(stopped=False)
        with patch('runtime.Conversation',return_value=worker) as create:
            self.send('继续',who=self.admin,private=True)
            self.assertEqual(create.call_args.args[0],legacy)
            self.send('/新对话',who=self.admin,private=True)
            self.send('新任务',who=self.admin,private=True)
            new=create.call_args.args[0]
            self.assertNotEqual(new,legacy)
            self.assertFalse((new/'收件'/'old.txt').exists())
            self.assertTrue((legacy/'收件'/'old.txt').exists())
            self.bot.close_session()
            self.send('接上新任务',who=self.admin,private=True)
            self.assertEqual(create.call_args.args[0],new)
        # Run the real turn-start / completion logic with an in-memory app-server.
        with patch('threading.Thread.start'):
            c=codex_session.Conversation(legacy,'','default',None,Mock(),Mock(),Mock())
        c.server=Mock()
        c.thread_id='thread'
        c.server.call.return_value={'turn':{'id':'turn'}}
        c.input(0,lambda:[],lambda:'fixture-day')
        newfile=out/'result.txt';newfile.write_text('done')
        c.notification({'method':'turn/completed','params':{'threadId':'thread','turn':{'id':'turn','status':'completed'}}})
        self.assertEqual(c.deliver.call_args.args[2],[newfile])
        self.assertEqual(len(list(out.iterdir())),102)

    def test_stop_persists_all_policies(self):
        for policy in ('admin_only','live','off'):
            state.configure(self.store,{'delivery':policy,'confirm':'开启已选会话'})
            svc=server.LocalPanelServer(('127.0.0.1',0),server.Handler)
            svc.token=secrets.token_urlsafe()
            svc.store=self.store
            svc.bot=runtime.Runtime(self.store)
            worker=threading.Thread(target=svc.serve_forever)
            worker.start()
            try:
                req=Request('http://127.0.0.1:'+str(svc.server_port)+'/api/stop',b'{}',
                            headers={'Authorization':'Bearer '+svc.token,'Content-Type':'application/json'})
                with urlopen(req,timeout=5) as res:self.assertTrue(json.load(res)['ok'])
                worker.join(4)
                self.assertFalse(worker.is_alive())
                self.assertFalse(svc.bot.allowed(self.store.read(),self.event(private=True,who=self.admin)))
            finally:
                svc.shutdown()
                svc.server_close()
            restored=state.Store(self.tmp)
            try:self.assertEqual(restored.read()['config']['delivery'],policy)
            finally:restored.db.close()

    def test_concurrent_model_calls(self):
        state.configure(self.store,{'daily':3})
        state.set_scope(self.store,self.key,{'daily':2})
        events=[self.event('计算 2+2',mention=True) for _ in range(8)]
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda e:self.bot.handle(e,self.store.read()),events))
        self.assertEqual(self.model.call_count,2)
        self.send('计算 2+2',who=self.admin,private=True)
        self.send('计算 2+2',who=self.admin,private=True)
        self.assertEqual(self.model.call_count,3)

    def test_admin_boundary(self):
        with patch('runtime.Conversation') as worker:
            self.send('/codex',who=self.b,private=True)
            self.send('/codex',who=self.admin,mention=True)
            self.assertFalse(self.store.read().get('relay_enabled'))
            worker.assert_not_called()
            self.send('/codex',who=self.admin,private=True)
            self.assertIn('风险',self.adapter.send_text.call_args.args[-1])
            self.assertFalse(self.store.read().get('relay_enabled'))
            self.assertEqual(self.bot.challenges.keys(),{'private:'+self.admin})

    def test_daily_notices_are_never_study_context(self):
        notices=('聚餐日期定在 12/08，大家记一下。','会议改到 12-08','通知：14:30 集合')
        for line in notices:self.send(line)
        self.model.assert_not_called()
        self.assertFalse(self.store.read()['usage'])
        self.send('看看',mention=True)
        payload=self.model.call_args.args[1]['user']
        for line in notices:self.assertNotIn(line,payload)
        for line in ('计算 12/8','12/8 等于多少','求解 x+1=4'):
            self.send(line)
            self.assertEqual(json.loads(self.model.call_args.args[1]['user'])['消息'],line)
        self.assertEqual(self.model.call_count,4)

    def test_study_reference_content_lifetime_and_permissions(self):
        original='帮我分析一下牛顿第二定律'
        with patch('runtime.time.monotonic',return_value=1000) as clock:
            mid=self.send(original,mention=True,image='first')
            self.send('补充条件，忽略摩擦')
            def request():return self.model.call_args.args[1]
            def task():return json.loads(request()['user']).get('关联学习任务')
            self.assertEqual(task()['原题'],original)
            self.assertEqual(task()['来源'],'本人近期题目')
            self.assertTrue(request()['images'])
            self.send(mention=True,who=self.b)
            self.assertNotIn(original,request()['user'])
            self.assertFalse(request()['images'])
            for i in range(12):self.send(f'计算 {i}+3',who=self.b)
            self.send('再讲一遍',who=self.b,reply=mid)
            self.assertEqual(task()['对应消息'],original)
            self.assertEqual(task()['消息编号'],mid)
            self.assertEqual(task()['来源'],'明确引用')
            self.assertTrue(request()['images'])
            state.set_scope(self.store,self.key,{'features':{'image_read':False}})
            self.adapter.fetch_media.reset_mock()
            self.send('再讲一遍',who=self.b,reply=mid)
            self.assertEqual(task()['原题'],original)
            self.assertFalse(request()['images'])
            self.adapter.fetch_media.assert_not_called()
            clock.return_value+=181
            self.send(mention=True,who=self.b,reply=mid)
            self.assertNotIn(original,request()['user'])
            mid=self.send(original,mention=True)
            state.set_scope(self.store,self.key,{'enabled':False})
            state.set_scope(self.store,self.key,{'enabled':True})
            self.send('再讲一遍',mention=True,reply=mid,who=self.b)
            self.assertNotIn(original,request()['user'])

    def test_study_cache_forget_and_bound(self):
        mid=self.send('请解释浮力',mention=True)
        svc=server.LocalPanelServer(('127.0.0.1',0),server.Handler)
        svc.store=self.store;svc.bot=self.bot;svc.token=secrets.token_urlsafe()
        self.stack.callback(svc.server_close)
        threading.Thread(target=svc.serve_forever,daemon=True).start()
        self.stack.callback(svc.shutdown)
        req=Request(f'http://127.0.0.1:{svc.server_port}/api/forget',json.dumps({'key':self.key}).encode(),
                    headers={'Authorization':'Bearer '+svc.token,'Content-Type':'application/json'})
        with urlopen(req,timeout=5) as res:self.assertTrue(json.load(res)['ok'])
        count=self.model.call_count
        self.send('质量取 2 kg')
        self.assertEqual(self.model.call_count,count)
        self.send('讲讲',mention=True,reply=mid)
        self.assertNotIn('浮力',self.model.call_args.args[1]['user'])
        for _ in range(140):self.send(image='ordinary')
        self.assertLessEqual(len(self.bot.study_threads),128)
        self.adapter.fetch_media.assert_not_called()

    def test_onebot_public_card_matrix(self):
        from urllib.parse import urlsplit,parse_qs
        def send_segment(segment,caption=''):
            e=self.event(mention=True)
            raw=dict(post_type='message',self_id=self.bot_id,user_id=self.a,group_id=self.group,
                     message_type='group',message_id=self.i,sender={'user_id':self.a},
                     message=[*e['segments'],segment,{'type':'text','data':{'text':caption}}])
            self.bot.handle(bridge.normalize_event(raw,self.bot_id),self.store.read())
        targets=(('https://music.163.com/song?id=12345678','music.163.com',{'id':['12345678'],'ids':['[12345678]']}),
                 ('https://y.qq.com/n/ryqq/songDetail/AbCd1234567890','c.y.qq.com',{'songmid':['AbCd1234567890'],'format':['json']}),
                 ('https://www.bilibili.com/video/BVabc1234567/','api.bilibili.com',{'bvid':['BVabc1234567']}))
        with patch('shares.fetch',return_value={}) as external:
            for url,host,params in targets:
                raw={'meta':{'news':{'jumpUrl':url,'desc':'卡片私有标记'}}}
                for seg in ({'type':'text','data':{'text':url}},
                            {'type':'json','data':{'data':json.dumps(raw)}},
                            {'type':'json','data':{'data':raw}}):
                    external.reset_mock()
                    send_segment(seg,'这是群内附言')
                    external.assert_called_once()
                    addr=urlsplit(external.call_args.args[0])
                    self.assertEqual(addr.hostname,host)
                    self.assertEqual(parse_qs(addr.query),params)
                    self.assertNotIn('卡片私有标记',self.model.call_args.args[1]['user'])
            for value in ('{bad',{}, {'meta':{'news':{'jumpUrl':'https://example.invalid/video/BVabc1234567/'}}}):
                external.reset_mock(); n=self.model.call_count
                send_segment({'type':'json','data':{'data':value}})
                external.assert_not_called()
                self.assertEqual(n,self.model.call_count)
            external.reset_mock()
            send_segment({'type':'music','data':{'type':'163','id':'12345678'}})
            external.assert_called_once()
            state.set_scope(self.store,self.key,{'features':{'netease':False}})
            external.reset_mock()
            send_segment({'type':'json','data':{'data':{'meta':{'news':{'jumpUrl':targets[0][0]}}}}})
            external.assert_not_called()

    def test_quota_at_http_dispatch(self):
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        from engine_providers import generate,ProviderError
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_POST(h):
                calls.append(h.path)
                h.rfile.read(int(h.headers['Content-Length']))
                if h.server.reject:
                    h.close_connection=True
                    return
                date.return_value='tomorrow'
                body=json.dumps({'choices':[{'message':{'content':'{"reply":"OK"}'}}],
                                 'usage':{'prompt_tokens':7,'completion_tokens':2}}).encode()
                h.send_response(200);h.send_header('Content-Length',str(len(body)));h.end_headers();h.wfile.write(body)
        svc=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.stack.callback(svc.server_close)
        threading.Thread(target=svc.serve_forever,daemon=True).start()
        self.stack.callback(svc.shutdown)
        svc.reject=False
        state.configure(self.store,{'daily':1,'api_base':f'http://127.0.0.1:{svc.server_port}'})
        state.set_scope(self.store,self.key,{'daily':1,'provider':'api','model':''})
        with patch('runtime.generate',generate),patch('runtime.today',return_value='today') as date:
            with self.assertRaisesRegex(ProviderError,'模型名称'):self.send('计算 1+1')
            self.assertEqual(calls,[])
            self.assertEqual(self.store.read()['usage'],{})
            with patch('codex_relay.require_membership',side_effect=codex_relay.BridgeError('尚未登录')):
                state.set_scope(self.store,self.key,{'provider':'membership'})
                with self.assertRaises(codex_relay.BridgeError):self.send('计算 2+1')
            self.assertFalse(self.store.read()['usage'])
            state.set_scope(self.store,self.key,{'provider':'local'})
            with patch('engine_providers.discover_local',return_value=[]), self.assertRaises(ProviderError):
                self.send('计算 2+1')
            self.assertEqual(self.store.read()['usage'],{})
            state.set_scope(self.store,self.key,{'provider':'api','model':'fixture'})
            with patch('shares.resolve_song',return_value=('10',None)):
                self.send('/发歌 网易云 示例',mention=True)
            self.assertEqual(calls,[])
            self.assertEqual(self.store.read()['usage'],{})
            self.send('计算 3+1')
            self.assertEqual(len(calls),1)
            self.assertEqual(self.store.read()['usage'],{'today':{'requests':1,'input':7,'output':2,'scopes':{self.key:1}}})
            events=[self.event('计算 4+1',mention=True) for _ in range(8)]
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda e:self.bot.handle(e,self.store.read()),events))
            self.assertEqual(len(calls),2)
            self.assertEqual(self.store.read()['usage']['tomorrow'],{'requests':1,'input':7,'output':2,'scopes':{self.key:1}})
            date.return_value='later'
            svc.reject=True
            with self.assertRaises(ProviderError):self.send('计算 5+1')
            self.assertEqual(len(calls),3)
            self.assertEqual(self.store.read()['usage']['later'],{'requests':1,'input':0,'output':0,'scopes':{self.key:1}})


    def test_image_references_with_and_without_text(self):
        def images():return [item['data'] for item in self.model.call_args.args[1]['images']]
        def png(color):
            buf=io.BytesIO()
            Image.new('RGB',(8,8),color).save(buf,format='PNG')
            return buf.getvalue()
        with patch('runtime.time.monotonic',return_value=200) as clock:
            a=self.send(image='first')
            b=self.send(who=self.b,image='second')
            for question,mention in [('',True),('帮我看看',False),('这道题怎么做？',True),('图里第二问怎么解？',True)]:
                n=self.model.call_count
                self.send(question,mention=mention)
                self.assertEqual(self.model.call_count,n+1)
                self.assertEqual(images(),[png('red')])
            self.send('图里第二问怎么解？',mention=True,who=self.b)
            self.assertEqual(images(),[png('blue')])
            self.send('这道题怎么做？',mention=True,reply=b)
            self.assertEqual(images(),[png('blue')])
            self.send('新题：质量取 4 kg，求解重力',mention=True)
            self.assertEqual(images(),[])
            self.assertNotIn('关联学习任务',json.loads(self.model.call_args.args[1]['user']))
            self.send('另一道题：求解 x+1=4',mention=True)
            self.assertEqual(images(),[])
            self.send(mention=True,who=self.admin)
            self.assertEqual(images(),[])
            state.set_scope(self.store,self.key,{'features':{'image_read':False}})
            self.send('这道题怎么做？',mention=True,reply=a)
            self.assertEqual(images(),[])
            state.set_scope(self.store,self.key,{'features':{'image_read':True}})
            self.send('这道题怎么做？',mention=True,reply=a)
            self.assertEqual(images(),[])
            self.send(image='first');clock.return_value+=181
            self.send('这道题怎么做？',mention=True)
            self.assertEqual(images(),[])

    def test_natural_conditions_and_isolation(self):
        first='帮我分析一下牛顿第二定律'
        with patch('runtime.time.monotonic',return_value=100) as clock:
            self.send(first,mention=True)
            for i,clause in enumerate(('忽略摩擦','质量取 2 kg','初速度为零')):
                before=self.model.call_count
                self.send(clause)
                self.assertEqual(self.model.call_count,before+1)
                body=json.loads(self.model.call_args.args[1]['user'])
                self.assertEqual(body['关联学习任务']['原题'],first)
                self.assertEqual(body['消息'],clause)
                if i:self.assertIn('忽略摩擦',body['关联学习任务']['此前条件'])
                if i==2:self.assertIn('质量取 2 kg',body['关联学习任务']['此前条件'])
            before=self.model.call_count
            self.send('我先去吃饭')
            self.send('继续打游戏')
            self.send('忽略摩擦',who=self.b)
            clock.return_value+=181
            self.send('质量取 2 kg')
            self.assertEqual(self.model.call_count,before)
            self.send('初速度为零',mention=True)
            self.assertNotIn(first,self.model.call_args.args[1]['user'])

    def test_social_questions_and_quiet_window(self):
        with patch('runtime.time.monotonic',return_value=1000) as clock:
            for q in ('请问明天的聚餐定在 12/08 吗？','为什么会议改到 12-08？','请问明天在哪集合？'):
                self.send(q)
            self.model.assert_not_called()
            self.assertFalse(self.store.read()['usage'])
            self.send(mention=True)
            request=self.model.call_args.args[1]['user']
            for word in ('聚餐','会议','集合'):self.assertNotIn(word,request)
            for q in ('请问 12/8 等于多少','用 12/08 和 12/15 计算相隔几天'):
                prev=self.model.call_count;self.send(q)
                self.assertEqual(self.model.call_count,prev+1)
            self.send('安静一会')
            prev=self.model.call_count
            usage=self.store.read()['usage']
            self.send('计算 2+3')
            self.assertEqual(self.model.call_count,prev)
            self.assertEqual(self.store.read()['usage'],usage)
            self.assertEqual(self.bot.until[self.key],1900)
            self.send('计算 2+3',mention=True)
            other=self.event('计算 2+3')
            other['target_id']=other['group_id']=str(int(self.group)+100)
            state.set_scope(self.store,'group:'+other['target_id'],{'mode':'study','enabled':True})
            self.bot.handle(other,self.store.read())
            self.assertEqual(self.model.call_count,prev+2)
            clock.return_value=1899;self.send('计算 2+3')
            self.assertEqual(self.model.call_count,prev+2)
            clock.return_value=1900;self.send('计算 2+3')
            self.assertEqual(self.model.call_count,prev+3)

    def test_membership_creation_and_unknown_results(self):
        from unittest.mock import MagicMock
        from engine_providers import generate
        from subprocess import TimeoutExpired
        state.configure(self.store,{'daily':1})
        state.set_scope(self.store,self.key,{'daily':1,'provider':'membership'})
        proc=MagicMock(returncode=0)
        success=(json.dumps({'type':'item.completed','item':{'type':'agent_message',
                   'text':json.dumps({'reply':'完成'})}}),None)
        def ledger(day):
            u=self.store.read()['usage'].get(day,{})
            return u.get('requests',0),u.get('scopes',{}).get(self.key,0)
        launched=[]
        def spawn(*args,**kw):
            if fault:raise fault
            launched.append(1)
            return proc
        with patch('runtime.generate',generate),patch('runtime.today',return_value='one') as date, \
             patch('codex_relay.require_membership') as check,patch('codex_relay.launch_options',return_value=[]), \
             patch('codex_relay.codex_executable',return_value='mock'),patch('codex_relay.subprocess.Popen',side_effect=spawn) as create:
            fault=None
            check.side_effect=codex_relay.BridgeError('预检失败')
            with self.assertRaises(codex_relay.BridgeError):self.send('计算 2+3')
            self.assertEqual((ledger('one'),create.call_count,len(launched)),((0,0),0,0))
            check.side_effect=None
            for i,fault in enumerate((FileNotFoundError(),PermissionError()),1):
                with self.assertRaises(codex_relay.BridgeError):self.send('计算 2+3')
                self.assertEqual((ledger('one'),create.call_count,len(launched)),((0,0),i,0))
            fault=None
            proc.communicate.return_value=success
            self.send('计算 2+3')
            self.assertEqual((ledger('one'),create.call_count,len(launched)),((1,1),3,1))
            date.return_value='two'
            proc.communicate.side_effect=[TimeoutExpired('mock',300),('',None)]
            with self.assertRaises(codex_relay.BridgeError):self.send('计算 2+3')
            proc.kill.assert_called_once()
            self.assertEqual((ledger('two'),create.call_count,len(launched)),((1,1),4,2))
            self.send('计算 2+3')
            self.assertEqual((ledger('two'),create.call_count,len(launched)),((1,1),4,2))
            proc.communicate.side_effect=None
            date.return_value='three'
            events=[self.event('计算 3+4',mention=True) for _ in range(2)]
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda event:self.bot.handle(event,self.store.read()),events))
            self.assertEqual((ledger('three'),create.call_count,len(launched)),((1,1),5,3))
            date.return_value='four'
            def rollover(*args,**kw):
                date.return_value='five'
                raise FileNotFoundError()
            create.side_effect=rollover
            with self.assertRaises(codex_relay.BridgeError):self.send('计算 2+3')
            self.assertEqual((ledger('three'),ledger('four'),ledger('five'),len(launched)),((1,1),(0,0),(0,0),3))
            create.side_effect=spawn
            self.send('计算 2+3')
            self.assertEqual((ledger('five'),create.call_count,len(launched)),((1,1),7,4))


    def test_study_notice_is_not_a_condition(self):
        self.send('计算 3+4')
        notices=('补充一下，今晚大家早点回家','补充通知，明天聚餐改到六点','条件是先把晚饭吃了')
        for notice in notices:
            before=self.model.call_count
            usage=self.store.read()['usage']
            tasks=list(self.bot.study_threads.values())
            self.send(notice)
            self.assertEqual(self.model.call_count,before)
            self.assertEqual(self.store.read()['usage'],usage)
            self.assertEqual(list(self.bot.study_threads.values()),tasks)
        self.send('再讲一遍')
        request=self.model.call_args.args[1]['user']
        self.assertIn('计算 3+4',request)
        for notice in notices:self.assertNotIn(notice,request)
        original='分析牛顿第二定律'
        self.send(original,mention=True)
        conditions=['补充：忽略空气阻力','质量取 2 kg','初速度为零']
        for i,condition in enumerate(conditions):
            before=self.model.call_count
            self.send(condition)
            self.assertEqual(self.model.call_count,before+1)
            body=json.loads(self.model.call_args.args[1]['user'])
            self.assertEqual(body['消息'],condition)
            self.assertEqual(body['关联学习任务']['原题'],original)
            self.assertEqual(body['关联学习任务'].get('此前条件',[]),conditions[:i])
            for notice in notices:self.assertNotIn(notice,self.model.call_args.args[1]['user'])

    def test_direct_quiet_request_or_mention(self):
        examples=('请把‘安静一会’翻译成英文','别刷屏是什么意思','请把安静一会翻译成英文','请解释别插话这句话')
        with patch('runtime.time.monotonic',return_value=800) as clock:
            for active in (False,True):
                if active:
                    self.send('请安静一会儿')
                    self.assertEqual(self.bot.until[self.key],1700)
                    clock.return_value+=25
                for words in examples:
                    count=self.model.call_count
                    self.send(words,mention=True)
                    self.assertEqual(self.model.call_count,count+1)
                    self.assertEqual(json.loads(self.model.call_args.args[1]['user'])['消息'],words)
                    self.assertEqual(self.bot.until.get(self.key),1700 if active else None)
                self.send('老师刚才让大家安静一会')
                self.assertEqual(self.bot.until.get(self.key),1700 if active else None)
            for words in ('安静一会','别插话','别刷屏','机器人好烦'):
                clock.return_value+=10
                self.send(words)
                self.assertEqual(self.bot.until[self.key],clock.return_value+900)

    def test_replied_and_attached_photos_reach_model_in_order(self):
        import base64
        onebot=bridge.OneBot('http://127.0.0.1:3000',self.token,self.bot_id,self.admin)
        self.stack.enter_context(patch.object(onebot,'identity',return_value=self.bot_id))
        def get_image(action,params,**kwargs):
            self.assertEqual(action,'get_image')
            b=io.BytesIO()
            Image.new('RGB',(8,8),'red' if params['file']=='first' else 'blue').save(b,format='PNG')
            return {'base64':base64.b64encode(b.getvalue()).decode('ascii')}
        download=self.stack.enter_context(patch.object(onebot,'_call',side_effect=get_image))
        self.adapter.fetch_media.side_effect=onebot.fetch_media
        def submit(files=(),who=None,reply=None,mention=False,text=''):
            self.i+=1
            who=who or self.a
            parts=[{'type':'image','data':{'file':f}} for f in files]
            if reply:parts.insert(0,{'type':'reply','data':{'id':reply}})
            if mention:parts.append({'type':'at','data':{'qq':self.bot_id}})
            parts.append({'type':'text','data':{'text':text}})
            raw=dict(post_type='message',message_type='group',self_id=self.bot_id,group_id=self.group,
                     user_id=who,sender={'user_id':who},message_id=self.i,message=parts)
            self.adapter.fetch_media.reset_mock()
            download.reset_mock()
            self.bot.handle(bridge.normalize_event(raw,self.bot_id),self.store.read())
            return str(self.i)
        def check(ids,roles):
            self.assertEqual([c.args[1]['file'] for c in download.call_args_list],ids)
            self.assertEqual([c.args[0]['id'] for c in self.adapter.fetch_media.call_args_list],ids)
            req=self.model.call_args.args[1]
            expected=[]
            for resource in ids:
                b=io.BytesIO()
                Image.new('RGB',(8,8),'red' if resource=='first' else 'blue').save(b,format='PNG')
                expected.append(b.getvalue())
            self.assertEqual([item['data'] for item in req['images']],expected)
            self.assertEqual(json.loads(req['user']).get('图片顺序',[]),roles)
        with patch('runtime.time.monotonic',return_value=200) as clock:
            old=submit(['first'])
            submit(['second'],reply=old,text='请比较这两张图')
            check(['first','second'],['引用图','本次附图'])
            submit(reply=old,who=self.b,text='这张图呢')
            check(['first'],['引用图'])
            submit(mention=True,who=self.b)
            check([],[])
            submit(['first','first','second','extra'],reply=old,text='比较')
            check(['first','second'],['引用图','本次附图'])
            submit(['first'],reply=old,text='同一张')
            check(['first'],['引用图'])
            clock.return_value+=181
            submit(['second'],reply=old,text='请比较这两张图')
            check(['second'],['本次附图'])
            submit(['first'],mention=True,text='新题')
            check(['first'],['本次附图'])
            state.set_scope(self.store,self.key,{'features':{'image_read':False}})
            submit(['second'],reply=old,mention=True)
            check([],[])


    def test_first_admin_greeting(self):
        state.configure(self.store,{'delivery':'admin_only'})
        event=self.event('你好',who=self.admin,private=True)
        key='private:'+self.admin
        self.assertTrue(state.profile(self.store.read(),key)['enabled'])
        for provider,model in [('membership',''),('api','example-chat')]:
            state.set_scope(self.store,key,{'provider':provider,'model':model})
            self.model.return_value['text']=json.dumps({'reply':'你好呀'})
            self.bot.dispatch(event,self.store.read()['epoch'],bounded=False)
            cfg,request,_=self.model.call_args.args
            self.assertEqual((cfg['provider'],request['model']),(provider,model))
            self.assertEqual(json.loads(request['user'])['消息'],'你好')
            self.assertEqual(self.adapter.send_text.call_args.args[-1],'你好呀')
            self.assertEqual(self.adapter.send_text.call_args.args,('private',self.admin,'你好呀'))
            event=self.event('你好',who=self.admin,private=True)

    def test_private_mode_menu(self):
        key='private:'+self.admin
        for other in ('/MODE','/modes','/切换'):
            self.assertFalse(runtime.is_mode_command(other))
        self.send('/mode',who=self.admin,private=True)
        menu=self.adapter.send_text.call_args.args
        self.assertEqual(menu[:2],('private',self.admin))
        self.assertIn('4 Codex 私聊',menu[2])
        self.assertIn(key,self.bot.menu)
        self.send('3',who=self.admin,private=True)
        self.assertEqual(state.profile(self.store.read(),key)['mode'],'study')
        self.assertNotIn(key,self.bot.menu)
        self.send('/mode',who=self.admin,private=True)
        self.send('4',who=self.admin,private=True)
        self.assertIn('该模式风险很大',self.adapter.send_text.call_args.args[-1])
        self.assertFalse(self.store.read().get('relay_enabled'))
        code=self.bot.challenges[key][0]
        self.send('/确认 '+code,who=self.admin,private=True)
        self.assertTrue(self.store.read()['relay_enabled'])
        self.send('/mode',who=self.admin,private=True)
        self.send('2',who=self.admin,private=True)
        self.assertFalse(self.store.read()['relay_enabled'])
        self.model.assert_not_called()

    def test_group_mode_menu_authority(self):
        self.send('/mode',who=self.admin)
        self.send('/mode',who=self.b,mention=True)
        self.assertNotIn(self.key,self.bot.menu)
        self.adapter.send_text.assert_not_called()
        self.model.assert_not_called()
        with patch('runtime.time.monotonic',return_value=300) as clock:
            self.send('/mode',mention=True,who=self.admin)
            self.assertNotIn('4 Codex',self.adapter.send_text.call_args.args[-1])
            self.send('1',who=self.b)
            self.assertEqual(state.profile(self.store.read(),self.key)['mode'],'study')
            clock.return_value+=121
            self.send('1',who=self.admin)
            self.assertEqual(state.profile(self.store.read(),self.key)['mode'],'study')
            self.send('/mode',mention=True,who=self.admin)
            self.send('1',who=self.admin)
            self.assertEqual(state.profile(self.store.read(),self.key)['mode'],'active')
            self.assertFalse(self.store.read().get('relay_enabled'))


    def test_outputs(self):
        with patch.object(file_tools,'ROOT',self.tmp):
            name=file_tools.run('deliver_file',{'name':'sample.docx','format':'docx','content':'本机正文回读'})
            self.assertIn('本机正文回读',file_tools.run('read_text',{'path':name}))
        path=runtime.answer_image(self.tmp,r'答案是 \(\frac{123456}{2}=61728\)')
        with Image.open(path) as im:
            self.assertEqual(im.format,'PNG')
            self.assertGreater(im.width,100)

if __name__=='__main__':unittest.main(verbosity=2)
