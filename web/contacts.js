const contacts={tab:"group",query:"",key:""};

function contactName(key){
 const [kind]=key.split(":");
 return state.scopes[key]?.name || state.directory?.[kind]?.[key] || state.observations?.[key]?.name || "";
}

function contactTab(key){
 const kind=key.split(":")[0], list=state.directory?.[kind];
 if(list && Object.hasOwn(list,key))return kind;
 if(kind==="group" && !state.directory_times?.group)return "group";
 return "other";
}

function portrait(key,name){
 const [kind,id]=key.split(":");
 const url=kind==="group"?"https://p.qlogo.cn/gh/"+id+"/"+id+"/100":"https://q1.qlogo.cn/g?b=qq&nk="+id+"&s=100";
 return '<span class="portrait" aria-hidden="true"><span>'+escape(Array.from(name)[0]||"Q")+'</span><img loading="lazy" referrerpolicy="no-referrer" src="'+escape(url)+'" alt=""></span>';
}

function contactInfo(key){
 const [kind,id]=key.split(":"),group=kind==="group",p=getScope(key);
 const obs=state.observations?.[key]||{};
 const topics=Object.entries(state.groups[key]||{}).sort((a,b)=>b[1]-a[1]);
 const likes=state.people[id]||[],notes=state.memory_notes?.[key]||[];
 const stats=state.topic_counts?.[key]||{topics:Object.fromEntries(topics),total:topics.reduce((n,row)=>n+row[1],0)};
 const history=group?Object.keys(state.keyword_history?.groups?.[key]||{}):(state.keyword_history?.people?.[id]||[]);
 const name=contactName(key)||(group?"群 "+id:"QQ "+id);
 let summary;
 if(notes.length)summary=notes.at(-1);
 else if(group && topics.length)summary="常聊"+topics.slice(0,3).map(t=>t[0]).join("、");
 else if(!group && likes.length)summary="提过喜欢"+likes.join("、");
 else if(group && stats.total)summary="已归类 "+format(stats.total)+" 条发言，等待更多重复话题";
 else if(obs.count)summary=group?"已观察 "+format(obs.count)+" 条发言，暂无通过校验的话题":"已记录互动，尚未形成长期印象";
 else if(history.length)summary="有旧版关键词记录，等待新版观察";
 else if(!p.memory)summary="记忆已关闭，暂无观察记录";
 else if(group && !p.enabled)summary="群会话已关闭，暂无观察记录";
 else if(group && state.config.delivery!=="live")summary="当前发送范围未开放群聊";
 else summary=group?"等待收到新的群消息":"等待在已开启的会话中遇见";
 return {kind,id,group,p,obs,topics,likes,history,notes,stats,name,summary};
}

function contactButton(key,action,label,extra=""){
 return '<button type="button" data-contact="'+escape(key)+'" data-contact-action="'+action+'" '+extra+'>'+label+'</button>';
}

function contactHead(key,i){
 return '<div class="contactHead">'+portrait(key,i.name)+'<div><strong>'+escape(i.name)+'</strong><small>'+(i.group?"群号 ":"QQ ")+escape(i.id)+'</small></div></div>';
}

function contactCard(key){
 const i=contactInfo(key);
 return '<article class="contactRow">'+contactHead(key,i)+'<div class="contactLinks">'+contactButton(key,"detail","查看记忆")+'<label class="check"><input type="checkbox" data-board-key="'+escape(key)+'" '+(i.p.on_board?"checked":"")+'>加入对话卡</label></div></article>';
}

function memoryEvidence(i){
 const obs=i.obs;
 const stamp=obs.last?new Date(obs.last*1000).toLocaleString("zh-CN",{hour12:false}):"暂无时间记录";
 const counts=Object.entries(i.stats.topics).sort((a,b)=>b[1]-a[1]);
 const remaining=i.stats.total-counts.reduce((n,row)=>n+row[1],0);
 if(remaining>0)counts.push(["其余话题合计",remaining]);
 const bars=counts.map(([name,n])=>{
  const pct=(100*n/i.stats.total).toLocaleString("zh-CN",{maximumFractionDigits:1});
  return '<div class="topicRow"><span>'+escape(name)+'</span><meter min="0" max="'+i.stats.total+'" value="'+n+'"></meter><b>'+pct+'% · '+format(n)+' 条</b></div>';
 }).join("");
 const chart=bars?'<h3>话题占比</h3><p class="muted">按已归类的 '+format(i.stats.total)+' 条发言计算，每条计一个主要话题。</p>'+bars:"";
 const older=i.notes.slice(0,-1).reverse();
 const memories=older.length?'<details open><summary>更多记忆 · '+older.length+'</summary><ul>'+older.map(note=>'<li>'+escape(note)+'</li>').join("")+'</ul></details>':"";
 const tags=i.likes.map(v=>'<span class="tag">'+escape(v)+'</span>').join("");
 const condition=!i.p.memory?"记忆已关闭，已有印象保留。":i.group&&!i.p.enabled?"群会话已关闭，暂停观察。":i.group&&state.config.delivery!=="live"?"全局发送范围未开放群聊，暂停观察。":
 i.group?"观察数是到达记忆环节的发言数。只有现有模型请求返回并通过隐私和原文证据校验的话题才计入占比。常聊话题需不同成员提到，或同一成员相隔至少一天再次提到。":"同一个 QQ 在已启用群聊中的公开表达、适合记住的内容共用这份档案。";
 return '<p class="muted">'+condition+'</p>'+memories+(i.group?chart:tags)+
 '<dl class="memoryFacts"><div><dt>新版观察发言</dt><dd>'+format(obs.count)+' 条</dd></div><div><dt>含表情的发言</dt><dd>'+format(obs.stickers)+' 条</dd></div><div><dt>最近观察</dt><dd>'+escape(stamp)+'</dd></div></dl>'+(i.history.length?'<details><summary>旧版关键词命中记录</summary><p class="muted">仅供回看，未用于当前印象。</p>'+i.history.map(t=>'<span class="tag">'+escape(t)+'</span>').join("")+'</details>':"");
}

function memoryDetail(key){
 const i=contactInfo(key);
 return '<div class="actions cap">'+contactButton(key,"back","‹ 返回通讯录")+'</div><section class="contactDetail">'+contactHead(key,i)+'<div class="actions">'+(i.p.on_board?contactButton(key,"config","打开对话卡"):contactButton(key,"join","加入对话卡并配置"))+'</div></section>'+
 section(i.group?"群聊印象":"人物印象",'<p class="impression">'+escape(i.summary)+'</p>' +memoryEvidence(i))+
 section("管理员补充",'<label class="field" for="notes">'+"仅管理员可见的备注"+'</label><textarea class="wideinput" id="notes" rows="4" maxlength="1800">'+escape(i.p.notes)+'</textarea><div class="actions">'+btn("保存补充","saveNote",true)+btn("清除此处记忆","forget")+'</div>');
}

function fillContactCards(){
 const query=contacts.query.trim().toLocaleLowerCase();
 const keys=getKeys().filter(k=>contactTab(k)===contacts.tab && (k+" "+contactName(k)).toLocaleLowerCase().includes(query));
 keys.sort((a,b)=>contactName(a).localeCompare(contactName(b),"zh-CN")||a.localeCompare(b));
 $("contactGrid").innerHTML=keys.length?keys.map(contactCard).join(""):'<p class="muted">'+(query?"没有匹配的名称或号码。":"当前分类没有档案。")+'</p>';
}

function drawContacts(main){
 if(contacts.key){main.innerHTML=memoryDetail(contacts.key);return;}
 const keys=getKeys(),tabs=[["group","QQ群"],["private","QQ 好友"],["other","其他档案"]];
 const times=state.directory_times||{},syncTime=n=>n?new Date(n*1000).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}):"尚未同步";
 main.innerHTML='<h1>通讯录与记忆</h1><div class="directoryTools"><div><label for="contactQuery">搜索名称或号码</label><input id="contactQuery" type="search" autocomplete="off" value="'+escape(contacts.query)+'"></div>'+btn("同步 QQ 通讯录","directory")+'<button type="button" data-page="scopes">进入对话卡</button>'+'</div><p class="muted syncTime">群列表 · '+escape(syncTime(times.group))+'　好友列表 · '+escape(syncTime(times.private))+'</p>'+
 '<div class="contactTabs" aria-label="通讯录分类">'+tabs.map(([k,title])=>'<button type="button" data-contact-tab="'+k+'" aria-pressed="'+(contacts.tab===k)+'">'+title+' <b>'+format(keys.filter(id=>contactTab(id)===k).length)+'</b></button>').join("")+'</div>'+
 (contacts.tab==="other"?'<p class="muted">这里保留群里遇见的人，以及当前通讯录之外的已有档案。</p>':'')+'<p class="muted">勾选后可在对话卡里统一配置。取消勾选会暂停该会话，保留记忆和配置。</p><div id="contactGrid"></div>';
 if(contacts.tab==="other")main.insertAdjacentHTML("beforeend",'<details><summary>按号码添加会话</summary><div class="fields">'+select("类型","newType",{group:"群聊",private:"私聊"},"private")+field("QQ 号或群号","newId")+'</div><div class="actions">'+btn("加入对话卡","manualCard")+'</div></details>');
 fillContactCards();
 $("contactQuery").oninput=e=>{contacts.query=e.target.value;fillContactCards();};
}

document.addEventListener("error",e=>{if(e.target.matches?.(".portrait img"))e.target.hidden=true;},true);
document.addEventListener("click",async e=>{
 const b=e.target.closest("button");if(!b)return;
 if(b.dataset.contactTab){contacts.tab=b.dataset.contactTab;contacts.query="";render();return;}
 const key=b.dataset.contact,action=b.dataset.contactAction;if(!key)return;
 if(action==="detail"){contacts.key=key;render();window.scrollTo(0,0);return;}
 if(action==="back"){contacts.key="";render();return;}
 if(action==="config"||action==="join"){
   try{if(action==="join"){await api("board",{key,selected:true});state=await api("state");}openBoardCard(key);}catch(err){alertUser(err.message);}return;
 }
});
document.addEventListener("change",async e=>{
 const box=e.target,key=box.dataset.boardKey;if(!key)return;
 box.disabled=true;
 try{await api("board",{key,selected:box.checked});await refresh();alertUser(box.checked?"已加入对话卡":"已移出对话卡并暂停此会话");}
 catch(err){box.checked=!box.checked;alertUser(err.message);}finally{box.disabled=false;}
});
