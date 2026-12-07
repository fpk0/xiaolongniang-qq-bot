import sys,unittest,tempfile,json,wave,base64,secrets
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import runtime as rt
import state,bridge,voices

class Routing(unittest.TestCase):
    def setUp(self):
        stack=ExitStack();self.addCleanup(stack.close);self.stack=stack
        folder=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.store=state.Store(folder);self.addCleanup(self.store.db.close)
        self.a,self.b,self.bot,self.g,self.g2=map(str,range(81001,81006))
        state.configure(self.store,dict(admin=self.a,bot=self.bot,delivery='live',confirm='开启已选会话'))
        self.group='group:'+self.g
        for k in (self.group,'group:'+self.g2):
            state.set_scope(self.store,k,{'enabled':True,'mode':'active','card':'default','features':{'voice':True}})
        stack.enter_context(patch.object(rt,'get_catalog',return_value={}))
        self.runbot=rt.Runtime(self.store)
        adapter=bridge.OneBot('http://127.0.0.1:3000',secrets.token_urlsafe(),self.bot,self.a,'live')
        stack.enter_context(patch.object(rt,'get_bridge',return_value=adapter))
        stack.enter_context(patch.object(adapter,'identity',return_value=self.bot))
        self.sent=[]
        def onebot(action,params,**kw):
            self.assertEqual(action,'send_group_msg');self.sent.append(params['message'])
            return {'message_id':10000+len(self.sent)}
        self.transport=stack.enter_context(patch.object(adapter,'_call',side_effect=onebot))
        self.model=Mock()
        def generate(cfg,request,member,start_inference):
            start_inference()
            return self.model(cfg,request,member)
        stack.enter_context(patch.object(rt,'generate',side_effect=generate))
        self.answer('bot')
        self.clock=stack.enter_context(patch.object(rt.time,'monotonic',return_value=3000.0))
        stack.enter_context(patch.object(rt.random,'random',return_value=1))
        self.clip=folder/'你好呀.wav'
        with wave.open(str(self.clip),'wb') as w:
            w.setparams((1,2,16000,0,'NONE',''));w.writeframes(b'\x00\x00'*48)
        card=state.profile(self.store.read(),self.group)['card']
        self.assertFalse(voices.library(self.store,card))
        voices.import_clip(self.store,card,self.clip.name,base64.b64encode(self.clip.read_bytes()))
        self.i=0
    def answer(self,who):
        self.model.return_value={'text':json.dumps({'reply':'我在','addressed_to':who}),'input_tokens':1,'output_tokens':1}
    def msg(self,text,at=None,who=None,reply=None,g=None):
        self.i+=1;who=who or self.a
        parts=[{'type':'text','data':{'text':text}}]
        if at:parts.append({'type':'at','data':{'qq':at}})
        if reply:parts.append({'type':'reply','data':{'id':reply}})
        event=bridge.normalize_event(dict(post_type='message',message_type='group',self_id=self.bot,group_id=g or self.g,user_id=who,
            sender={'user_id':who,'nickname':'同桌甲' if who==self.a else '同桌乙'},message_id=self.i,message=parts),self.bot)
        self.clock.return_value+=1
        self.runbot.dispatch(event,self.store.read()['epoch'],bounded=False)
    def check_record(self):
        seg=self.sent[-1][0];self.assertEqual(seg['type'],'record')
        self.assertEqual(base64.b64decode(seg['data']['file'].removeprefix('base64://')),self.clip.read_bytes())
    def test_sample(self):
        for txt,at in [('小龙娘，发条语音听听',None),('你能不能给我发一条语音吗',self.bot)]:
            self.msg(txt,at=at);self.check_record()
        self.model.assert_not_called();self.assertFalse(self.store.read()['usage'])
    def test_bundled_roles_and_voice_samples(self):
        self.assertEqual(state.profile(self.store.read(),'group:99999')['card'],'longniang')
        for card,name,count in (('longniang','小龙娘',12),('dayu','大肥鱼',66)):
            self.assertEqual(self.store.read()['cards'][card]['name'],name)
            clips=voices.library(self.store,card)
            self.assertEqual(len(clips),count)
            state.set_scope(self.store,self.group,{'card':card})
            self.msg('发条语音',at=self.bot)
            voice=self.sent[-1][0]
            self.assertEqual(voice['type'],'record')
            self.assertIn(base64.b64decode(voice['data']['file'].removeprefix('base64://')),
                          [clip.read_bytes() for clip in clips.values()])
        self.model.assert_not_called()
    def test_feature_and_empty(self):
        state.set_scope(self.store,self.group,{'features':{'voice':False}})
        self.msg('发条语音',at=self.bot);self.assertIn('没开启',self.sent[-1][0]['data']['text'])
        state.set_scope(self.store,self.group,{'features':{'voice':True}});
        card=state.profile(self.store.read(),self.group)['card']
        for clip in voices.library(self.store,card).values():clip.unlink()
        self.msg('小龙娘，发语音');self.assertIn('语音包是空',self.sent[-1][0]['data']['text']);self.model.assert_not_called()
    def test_voice_failure(self):
        original=self.transport.side_effect
        def fail_record(action,params):
            if params['message'][0]['type']=='record':raise bridge.BridgeError('模拟拒绝')
            return original(action,params)
        self.transport.side_effect=fail_record
        self.msg('发条语音',at=self.bot)
        self.assertEqual(len(self.sent),1);self.assertIn('没有确认成功',self.sent[-1][0]['data']['text'])
        self.assertTrue(any('发送语音失败' in row for row in self.runbot.log))
    def test_direct_and_follow(self):
        self.msg('小龙娘，在吗');self.assertEqual(self.model.call_count,1)
        self.msg('那你觉得呢');self.assertEqual(self.model.call_count,2)
        self.assertEqual(json.loads(self.model.call_args.args[1]['user'])['本地称呼线索'],'对机器人说')
        self.msg('再发条语音听听');self.check_record()
        self.msg('我也是');self.assertEqual(self.model.call_count,3)
    def test_others(self):
        self.msg('发条语音',at=self.b);self.msg('你觉得呢',reply='999');self.msg('小明，你怎么看？')
        self.assertFalse(self.sent);self.model.assert_not_called()
        self.msg('同桌甲',who=self.b);self.msg('同桌乙，你能发条语音吗');self.assertFalse(self.sent)
    def test_own_reply_group_isolation(self):
        self.msg('小龙娘，发语音');self.msg('那你呢',who=self.b,reply='10001')
        self.assertEqual(self.model.call_count,1)
        self.msg('那你呢',reply='10001',g=self.g2);self.assertEqual(self.model.call_count,1)
    def test_ambiguous(self):
        self.answer('other');self.msg('你怎么看');self.assertFalse(self.sent);self.assertEqual(self.model.call_count,1)
        usage=self.store.read()['usage'][rt.today()]
        self.assertEqual((usage['requests'],usage['scopes'][self.group]),(1,1))
        self.assertNotIn(self.a,self.model.call_args.args[1]['user'])
        self.answer('bot');self.msg('发条语音');self.check_record()
        self.answer('other');self.msg('帮我看看',at=self.b);self.msg('你觉得呢')
        self.assertEqual(len(self.sent),1)
    def test_silent_model_turn_can_still_observe_a_public_topic(self):
        self.model.return_value={'text':json.dumps({
            'reply':'','addressed_to':'other',
            'memory':{'topic':'天文观测','topic_evidence':'观测木星'},
        }),'input_tokens':1,'output_tokens':1}
        self.msg('你怎么看，适合观测木星吗')
        self.assertEqual(self.store.read()['topic_counts'][self.group]['topics'],{'天文观测':1})
        self.assertFalse(self.store.read()['groups'][self.group])
        self.msg('你觉得呢，那晚也能观测木星吗',who=self.b)
        self.assertEqual(self.store.read()['groups'][self.group],{'天文观测':2})
        self.assertEqual(json.loads(self.model.call_args.args[1]['user'])['已归类的话题名称'],['天文观测'])
        self.msg('你怎么看，我今天下班好晚',who=self.b)
        self.assertEqual(self.store.read()['topic_counts'][self.group]['total'],2)
        self.msg('同桌甲，你怎么看，适合观测木星吗',at=self.a,who=self.b)
        self.assertEqual(self.model.call_count,3)
        self.assertFalse(self.sent)

    def test_quiet_and_ambient(self):
        self.msg('安静一会');self.msg('小龙娘，发语音');self.assertFalse(self.sent)
        self.msg('发语音',at=self.bot);self.check_record()
        self.clock.return_value+=1000
        self.msg('今天天气不错');self.assertEqual(len(self.sent),1);self.model.assert_not_called()
    def test_discussing_voice_is_not_a_play_request(self):
        for words in ('她刚发过语音','别发语音','怎么发语音','把作业用语音读出来','语音'):
            self.assertFalse(rt.voice_sample_request(words,{'小龙娘'}))

    def test_voice_switch_by_admin(self):
        self.msg('/功能 关闭 语音',at=self.bot)
        self.assertFalse(state.profile(self.store.read(),self.group)['features']['voice'])
        self.msg('/功能 开启 语音',at=self.bot,who=self.b)
        self.assertFalse(state.profile(self.store.read(),self.group)['features']['voice'])
        self.msg('/功能 开启 语音',at=self.bot)
        self.msg('小龙娘，发一条语音听听')
        self.check_record()

    def test_quiet_named_and_study_boundaries(self):
        state.set_scope(self.store,self.group,{'mode':'quiet'})
        self.msg('小龙娘，在吗')
        self.assertEqual(self.model.call_count,1)
        self.msg('那你呢')
        self.assertEqual(self.model.call_count,2)
        self.msg('小龙娘说她等会儿回来',who=self.b)
        self.assertEqual(self.model.call_count,2)
        state.set_scope(self.store,self.group,{'mode':'study'})
        self.msg('你怎么看');self.msg('小龙娘，发语音')
        self.assertEqual(self.model.call_count,2)
        self.msg('发语音',at=self.bot);self.check_record()
        self.assertEqual(self.model.call_count,2)

    def test_authority(self):
        self.msg('/mode',who=self.a);self.assertFalse(self.sent)
        self.msg('/mode',at=self.bot);self.assertIn('活跃水群',self.sent[-1][0]['data']['text'])
        self.msg('1',who=self.a);self.model.assert_not_called()

if __name__=='__main__':unittest.main(verbosity=2)
