const board={key:"",drafts:new Map(),busy:false};
function openBoardCard(key){
 board.key=key;page="scopes";render();
 document.querySelector(".boardCard.open")?.scrollIntoView({block:"start"});
}
function savedCard(key){
 const p=getScope(key),admin=key==="private:"+state.config.admin;
 return {...p,mode:admin&&state.relay_enabled?"codex":p.mode,relay_model:state.config.relay_model,relay_effort:state.config.relay_effort};
}
function formCard(key){
 const saved=savedCard(key),draft=board.drafts.get(key)||{};
 return {...saved,...draft,features:{...saved.features,...draft.features}};
}
function cardEditor(key,i){
 const p=formCard(key),admin=key==="private:"+state.config.admin,relay=p.mode==="codex";
 const options={...modes};if(!i.group)options.codex=admin?"Codex 私聊 · 第四模式":"Codex 私聊 · 仅管理员可用";
 const features=Object.entries(labels).filter(([k])=>k!=="checkin"||i.group);
 const model=relay?{provider:"membership",model:p.relay_model,effort:p.relay_effort}:p;
 return '<div id="cardEditor"><div class="checks">'+check("启用这个会话","enabled",p.enabled)+check("启用长期记忆","memory",p.memory)+'</div><div class="fields">'+field("会话别名","alias",p.name)+select("对话模式","mode",options,p.mode,admin?[]:["codex"])+
 (relay?'<p class="note full">第四模式使用本机 Codex。管理员私聊中的指令和附件会进入本机工作区。</p>':select("模型连接","provider",providers,p.provider)+select("人物卡","card",Object.fromEntries(Object.entries(state.cards).map(([k,v])=>[k,v.name])),p.card))+
 modelPanel(model,relay)+(relay?"":field("主动接话倍率（0–200%）","activity",p.activity,"number"))+field("此会话每日请求上限","scopeDaily",p.daily,"number")+'</div><h3>会话功能</h3><p class="note">学习群在本机识别题目，日常安排问句通常不触发。三分钟内，本人可带文字 @ 续问题图或直接补充条件。引用以本群原消息为准，另起新题不带旧图。最多暂存 128 条，识图关闭时不传图。发“安静一会”可暂停本群未 @ 的自动回答 15 分钟。</p><p class="note">分享识别支持平台链接、BV 号、音乐段和含平台跳转链接的 JSON 卡；需适配器支持相应消息格式。</p><div class="checks">'+features.map(([k,v])=>check(v,k,p.features[k])).join("")+'</div>'+
 '<h3>'+(i.group?"群聊记忆":"人物记忆")+'</h3><p class="impression">'+escape(i.summary)+'</p>'+memoryEvidence(i)+
 '<label class="field">仅管理员可见的备注<textarea id="notes" rows="3" maxlength="1800">'+escape(p.notes)+'</textarea></label><label class="field">给机器人的会话约定（模型可见）<textarea id="scopeInstructions" rows="3" maxlength="1800">'+escape(p.instructions||'')+'</textarea></label><div class="actions"><button type="button" class="primary" data-board-action="save">保存这张卡</button><button type="button" data-board-action="erase">清除此处记忆</button></div></div>';
}
function drawBoard(main){
 const keys=getKeys().filter(k=>getScope(k).on_board);
 main.innerHTML='<h1>对话卡</h1><div class="boardTools"><button type="button" class="primary" data-page="memory">从通讯录勾选</button>'+btn("开启卡片中的群","batchOn")+btn("关闭全部群","batchOff")+'</div><div class="boardGrid">'+keys.map(key=>{
  const i=contactInfo(key),p=savedCard(key),open=board.key===key;
  const featureNames=Object.keys(labels).filter(k=>p.features[k]&&(i.group||k!=="checkin")).map(k=>labels[k]);
  return '<article class="boardCard '+(open?"open":"")+'">'+contactHead(key,i)+'<p class="liveMode">'+(p.enabled?"已启用":"已暂停")+' · '+escape(modes[p.mode]||"Codex 私聊 · 第四模式")+'</p><small>'+escape(featureNames.join(" · ")||"功能均已关闭")+'</small><div class="actions"><button type="button" data-edit-card="'+escape(key)+'" aria-expanded="'+open+'">'+(open?"收起配置":"展开配置与记忆")+'</button></div>'+(open?cardEditor(key,i):"")+'</article>';
 }).join("")+'</div>'+(!keys.length?'<p class="muted">先从通讯录勾选群或好友，勾选后会在这里生成对话卡。</p>':"");
 if($("cardEditor")){
  const p=formCard(board.key);wireModel(p.mode==="codex"?{provider:"membership",model:p.relay_model,effort:p.relay_effort}:p,p.mode==="codex");
 }
}
function draftField(field,value,feature=false){
 const key=board.key,saved=savedCard(key),draft=board.drafts.get(key)||{};
 const patch=feature?(draft.features??={}):draft;
 if((feature?saved.features[field]:saved[field])===value)delete patch[field];else patch[field]=value;
 if(draft.features&&!Object.keys(draft.features).length)delete draft.features;
 board.drafts.set(key,draft);
}
function boardInput(e){
 const t=e.target;if(!t.closest("#cardEditor"))return;
 const flag=t.dataset.check;
 if(flag){draftField(flag,t.checked,flag in labels);return;}
 const relay=$("mode").value==="codex";
 if(t.id==="mode"){draftField("mode",t.value);render();return;}
 if(t.id==="provider")draftField("provider",t.value);
 if(["model","provider","effort"].includes(t.id)){
   draftField(relay?"relay_model":"model",$("model").value);
   draftField(relay?"relay_effort":"effort",$("effort").dataset.value);return;
 }
 const field={scopeInstructions:"instructions",notes:"notes",activity:"activity",scopeDaily:"daily",alias:"name",card:"card"}[t.id];
 if(field)draftField(field,t.type==="number"?Number(t.value):t.value);
}
document.addEventListener("input",e=>{if(!e.target.matches("select"))boardInput(e);});
document.addEventListener("change",boardInput);
document.addEventListener("click",async e=>{
 const b=e.target.closest("button");if(!b)return;
 if(b.dataset.editCard){
   board.key=board.key===b.dataset.editCard?"":b.dataset.editCard;
   render();return;
 }
 const act=b.dataset.boardAction;if(!act||board.busy)return;
 const key=board.key,patch=board.drafts.get(key)||{};
 board.busy=true;b.disabled=true;
 try{
  if(act==="save"){
   let confirmText="";
   if(patch.mode==="codex"&&!state.relay_enabled){
    if(!confirm("该模式风险很大。管理员私聊里的指令和附件会交给本机 Codex 执行，产物会传回管理员 QQ。确认开启？"))return;
    confirmText="开启 Codex 私聊";
   }
   await api("conversation",{key,patch,confirm:confirmText});board.drafts.delete(key);
  }else if(act==="erase"){
   if(!confirm("清除这张卡的观察记录和管理员补充？"))return;
   await api("forget",{key});delete patch.notes;
  }
  await refresh();alertUser(act==="save"?"这张卡已保存":"此处记忆已清除");
 }catch(err){alertUser(err.message);}finally{board.busy=false;b.disabled=false;}
});

function boardSignature(s){
 return JSON.stringify([s.epoch,s.scopes,s.directory,s.directory_times,s.relay_enabled,s.config.relay_model,s.config.relay_effort,s.groups,s.people,s.memory_notes,s.topic_counts,s.observations]);
}
let pollingBoard=false;
setInterval(async()=>{
 if(!state || pollingBoard || board.busy || !["scopes","memory"].includes(page))return;
 const previous=state;pollingBoard=true;
 try{
  const fresh=await api("state");
  if(state!==previous||board.busy||!["scopes","memory"].includes(page)||boardSignature(fresh)===boardSignature(state))return;
  const focus=document.activeElement,id=focus?.id,selection=["text","textarea","search"].includes(focus?.type)?[focus.selectionStart,focus.selectionEnd]:null;
  const note=page==="memory"&&contacts.key&&$("notes")&&$("notes").value!==getScope(contacts.key).notes?$("notes").value:null;
  state=fresh;render();
  if(note!==null&&$("notes"))$("notes").value=note;
  if(id&&$(id)){$(id).focus({preventScroll:true});if(selection)$(id).setSelectionRange(...selection);}
 }catch{}finally{pollingBoard=false;}
},3000);
