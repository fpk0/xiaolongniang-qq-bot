const $=id=>document.getElementById(id);
const fragment=location.hash.slice(1);
if(/^[A-Za-z0-9_-]{48,80}$/.test(fragment)){sessionStorage.setItem("xiaolongniang.access",fragment);history.replaceState(null,"","/");}
let state,page="home",noticeTimer;
const labels={voice:"发 QQ 语音",image_read:"识别图片",image_send:"发送题解图",sticker_read:"识别表情包",sticker_send:"发送收藏表情",reaction:"贴 QQ 表情",poke:"拍一拍",netease:"网易云音乐",qqmusic:"QQ 音乐",bili:"B 站视频与字幕",checkin:"每日群打卡"};
const modes={active:"活跃水群",quiet:"潜水闭麦",study:"学习答疑"};
const providers={membership:"ChatGPT 会员",api:"兼容 API",local:"本地模型服务"};
const delivery={admin_only:"仅管理员私聊",off:"全部停发",live:"已启用的会话"};
const escape=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const format=n=>Number(n||0).toLocaleString("zh-CN");
function alertUser(msg){$("notice").textContent=msg;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>$("notice").textContent="",4500);}
async function api(path,body){
 const r=await fetch("/api/"+path,{method:body?"POST":"GET",headers:{"Authorization":"Bearer "+(sessionStorage.getItem("xiaolongniang.access")||""),"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
 const d=await r.json();if(!r.ok)throw Error(d.error||"本地服务未响应");return d;
}
function opts(values,current,disabled=[]){return Object.entries(values).map(([v,n])=>'<option value="'+escape(v)+'" '+(disabled.includes(v)?"disabled ":"")+(v===current?'selected':'')+'>'+escape(n)+'</option>').join("");}
function field(label,id,value="",type="text"){return '<label>'+label+'<input type="'+type+'" id="'+id+'" value="'+escape(value)+'" autocomplete="off"></label>';}
function select(label,id,values,v,disabled=[]){return '<label>'+label+'<select id="'+id+'">'+opts(values,v,disabled)+'</select></label>';}
function check(label,k,v){return '<label class="check"><input type="checkbox" data-check="'+escape(k)+'" '+(v?'checked':'')+'>'+escape(label)+'</label>';}
function btn(label,act,primary=false){return '<button type="button" data-act="'+act+'" '+(primary?'class="primary"':'')+'>'+label+'</button>';}
function section(title,body){return '<section><h2>'+title+'</h2>'+body+'</section>';}
function getKeys(){return [...new Set([...(state.config.admin?["private:"+state.config.admin]:[]),...Object.keys(state.scopes),...Object.keys(state.directory?.group||{}),...Object.keys(state.directory?.private||{}),...Object.keys(state.memory_notes||{}),...Object.keys(state.observations||{}),...Object.keys(state.groups),...Object.keys(state.keyword_history?.groups||{}),...Object.keys({...state.keyword_history?.people,...state.people}).map(id=>"private:"+id)])];}
function getScope(k){return {...state.defaults,enabled:k==="private:"+state.config.admin,...state.scopes[k],on_board:state.scopes[k]?.on_board??(state.scopes[k]?.enabled??(k==="private:"+state.config.admin))};}
function modelPanel(p,relay=false){
 const catalog=modelChoices(relay?"membership":p.provider);
 return '<label>模型<input id="model" list="models" value="'+escape(p.model)+'" placeholder="'+(relay||p.provider==="membership"?"Codex 默认":"填写模型 ID")+'"><datalist id="models">'+catalog.map(x=>'<option value="'+escape(x)+'">').join("")+'</datalist></label><div class="full eff" id="eff"></div>';
}
function slider(provider,model,value){
 const cap=provider==="membership"?(state.catalog[model]||[]):provider==="local"&&state.config.local_protocol==="openai"?[]:window.xiaolongniangReasoning.describe(provider,model,state.config.api_base).levels;
 const levels=cap.length?cap:["default"];const recommended=window.xiaolongniangReasoning.describe(provider,model,state.config.api_base).defaultLevel;
 const idx=Math.max(0,levels.indexOf(levels.includes(value)?value:recommended));
 $("eff").innerHTML='<label for="effort">思考强度　<strong id="level"></strong></label><input id="effort" type="range" min="0" max="'+(levels.length-1)+'" value="'+idx+'" '+(levels.length===1?"disabled":"")+'><small><span>'+escape(window.xiaolongniangReasoning.label(levels[0]))+'</span><span>'+escape(cap.length?window.xiaolongniangReasoning.label(cap.at(-1)):"模型未公布可调挡位")+'</span></small>';
 const range=$("effort");function tint(){const i=Number(range.value);range.dataset.value=levels[i];$("level").textContent=window.xiaolongniangReasoning.label(levels[i]);range.setAttribute("aria-valuetext",$("level").textContent);$("eff").style.setProperty("--fill",i/Math.max(1,levels.length-1));}range.oninput=tint;tint();
}
function wireModel(p,relay=false){
 const provider=()=>relay?"membership":$("provider").value;
 const change=()=>slider(provider(),$("model").value.trim(),$("effort")?.dataset.value||"default");
 $("model").oninput=change;
 if(!relay)$("provider").onchange=()=>{const ids=modelChoices(provider());$("model").value=ids[0]||"";$("models").innerHTML=ids.map(x=>'<option value="'+escape(x)+'">').join("");slider(provider(),$("model").value,"default");loadCardModels(provider());};
 slider(provider(),p.model,p.effort);if(!relay)loadCardModels(p.provider);
}
function render(){
 document.querySelectorAll("[data-page]").forEach(b=>b.classList.toggle("selected",b.dataset.page===page));$("status").textContent=state.status;
 const c=state.config,m=$("main"),date=new Date(),day=[date.getFullYear(),String(date.getMonth()+1).padStart(2,"0"),String(date.getDate()).padStart(2,"0")].join("-"),u=state.usage[day]||{};
 if(page==="home"){
 const count=Object.entries(state.scopes).filter(([k,p])=>k.startsWith("group:")&&p.enabled).length;
 m.innerHTML='<h1>运行总览</h1><div class="hero"><h2>'+escape(state.status)+'</h2><p>当前允许发送给'+delivery[c.delivery]+'。'+(c.delivery==='off'?'需要恢复时，在连接与隐私中选择发送范围并保存。':'')+(c.bot?'机器人 QQ '+escape(c.bot):'首次使用请绑定机器人和管理员 QQ。')+'</p>'+btn("管理连接","settings",true)+'</div><div class="stats">'+[["今日模型请求",format(u.requests)+" / "+format(c.daily)],["已记录 token",format((u.input||0)+(u.output||0))],["已启用的群",count]].map(([k,v])=>'<div class="stat"><small>'+k+'</small><strong>'+v+'</strong></div>').join("")+'</div><p class="note">会员推理成功创建 Codex 进程后计次，HTTP 模型开始发送推理请求时计次。启动失败与显式点歌不计，启动后超时或断连仍计。token 归入原请求日。</p>'+section("最近运行记录",state.log.length?state.log.map(x=>'<div class="item">'+escape(x)+'</div>').join(""):'<p class="muted">还没有运行异常。</p>')+section("今日群打卡",Object.entries(state.marks).filter(([k])=>k.endsWith(day)).map(([k,v])=>'<div class="item">'+escape(k.split(":")[1])+'　'+escape(v)+'</div>').join("")||'<p class="muted">今天还没有打卡记录。</p>');return;
 }
 if(page==="settings"){
 m.innerHTML='<h1>连接与隐私</h1>'+section("QQ 身份与发送范围",'<p class="note">只有这里登记的 QQ 有管理权限。首次测试请选择「仅管理员私聊」。</p><div class="fields">'+field("管理员 QQ","admin",c.admin)+field("机器人 QQ","bot",c.bot)+field("OneBot HTTP 地址","http",c.http)+field("OneBot 正向 WebSocket 地址","ws",c.ws)+field("HTTP 令牌"+(state.has_secret.http_token?" · 已保存":""),"http_token","","password")+field("WebSocket 令牌"+(state.has_secret.ws_token?" · 已保存":""),"ws_token","","password")+select("发送范围","delivery",delivery,c.delivery)+'</div>')+section("模型连接与用量",'<div class="fields">'+select("API 服务","preset",Object.fromEntries(Object.entries(cloudPresets).map(([k,v])=>[k,v[0]])),Object.keys(cloudPresets).find(k=>cloudPresets[k][1]===c.api_base)||"custom")+field("API 基础地址","api_base",c.api_base)+select("API 协议","api_protocol",{auto:"按地址识别",openai:"OpenAI Chat Completions",responses:"OpenAI Responses",anthropic:"Anthropic Messages"},c.api_protocol||"auto")+field("API 密钥"+(state.has_secret.api_key?" · 已保存":""),"api_key","","password")+field("本地服务地址（留空自动检测）","local_base",c.local_base)+select("本地协议","local_protocol",{auto:"自动识别",ollama:"Ollama",openai:"OpenAI 兼容"},c.local_protocol||"auto")+field("本地服务密钥（如需要）","local_key","","password")+field("全局每日请求上限","daily",c.daily,"number")+field("每日 token 停用阈值（0 为不限）","token_limit",c.token_limit,"number")+'</div><p class="note">按模型返回的用量累计。达到 token 阈值后停止新请求，最后一次请求可能超过阈值。</p>')+section("管理员私聊 · Codex",'<div class="fields">'+modelPanel({model:c.relay_model},true)+'</div><p class="note">管理员在 QQ 私聊发送 /codex 并确认风险提示后开启。仅在本机数据下的专用项目目录工作。</p>')+'<div class="actions">'+btn("保存连接设置","saveSettings",true)+btn("核验 QQ 登录","test")+btn("同步 QQ 通讯录","sync")+'</div>';
 $("ws").closest(".fields").insertAdjacentHTML("beforeend",field("适配器附件缓存目录（仅路径型附件需要）","cache_dir",c.cache_dir));
 $("token_limit").closest("section").insertAdjacentHTML("beforeend",btn("查询会员用量与 API 余额","quota")+'<p id="quota" aria-live="polite"></p>');
 m.insertAdjacentHTML("beforeend",'<div class="actions">'+btn("停止 小龙娘 服务","stop")+'</div>');
 wireConnections();wireModel({model:c.relay_model,effort:c.relay_effort},true);return;
 }
 if(page==="scopes"){drawBoard(m);return;}
 if(page==="cards"){
 m.innerHTML='<h1>人物卡</h1><div class="actions cap">'+btn("导入 JSON 人物卡","import",true)+'</div><div class="tiles">'+Object.entries(state.cards).map(([id,c])=>section(escape(c.name),'<p class="muted">'+escape(c.summary)+'</p><p>'+escape(c.prompt)+'</p><details data-voice-card="'+escape(id)+'"><summary>角色语音包</summary><label>导入语音文件<input type="file" multiple accept=".mp3,.wav,.ogg,.amr,.silk"></label><label>导入文件夹<input type="file" multiple webkitdirectory></label><p role="status"></p></details>')).join("")+'</div>';wireVoicePacks();return;
 }
 if(page==="memory")drawContacts(m);
}
async function refresh(){state=await api("state");render();}
async function action(name){
 if(name==="settings"){page=name;render();return;}
 let msg="已保存";
 if(name==="saveSettings"){const d={};for(const k of ["admin","bot","http","ws","delivery","http_token","ws_token","api_base","api_key","api_protocol","local_base","local_key","local_protocol","daily","token_limit"])d[k]=$(k).value;
 if(d.delivery==="live"&&state.config.delivery!=="live"){if(!confirm("允许机器人在已启用的群和私聊中真实发送消息，并执行打开的打卡功能？"))return;d.confirm="开启已选会话";}
 if(state.config.admin&&d.admin!==state.config.admin&&!confirm("更换管理员会结束当前 Codex 会话，并清除旧身份的会话配置与记忆。继续？"))return;
 if(state.config.bot&&d.bot!==state.config.bot&&!confirm("更换机器人会清除旧身份的会话配置与记忆。继续？"))return;
 d.cache_dir=$("cache_dir").value;d.relay_model=$("model").value;d.relay_effort=$("effort").dataset.value;await api("config",d);}
 else if(name==="quota"){const d=await api("quota",{});$("quota").textContent="会员 · "+d.member+"　 API · "+d.api;return;}
 else if(name==="stop"){if(confirm("停止本机 小龙娘 并关闭全部发送？")){await api("stop",{});state=null;$("status").textContent="已停止";$("main").textContent="服务已停止。双击项目目录里的「启动 小龙娘.cmd」可以再次打开。";}return;}
 else if(name==="test"){msg=(await api("check",{})).message;}
 else if(name==="manualCard"){const key=$("newType").value+":"+$("newId").value.trim();await api("board",{key,selected:true});state=await api("state");openBoardCard(key);return;}
 else if(name==="directory"){await api("directory",{});msg="群和好友已同步";}
 else if(name==="sync"){await api("directory",{});msg="群和好友已同步";contacts.key="";page="memory";}
 else if(name==="batchOn"||name==="batchOff"){const keys=getKeys().filter(k=>k.startsWith("group:")&&getScope(k).on_board);await api("batch",{keys,off:name==="batchOff"});}
 else if(name==="import"){$("upload").click();return;}
 else if(name==="saveNote"){await api("scope",{key:contacts.key,notes:$("notes").value});}
 else if(name==="forget"){if(!confirm("清除此处的观察和管理员备注？"))return;await api("forget",{key:contacts.key});}
 await refresh();alertUser(msg);
}
document.addEventListener("click",async e=>{const b=e.target.closest("button");if(!b)return;
 if(b.dataset.page){page=b.dataset.page;if(page==="memory")contacts.key="";if(state)render();if(page==="memory"){try{const fresh=await api("state");if(page==="memory"&&!contacts.key&&document.activeElement!==$("contactQuery")){state=fresh;render();}}catch(err){alertUser(err.message);}}return;}if(!b.dataset.act)return;
 b.disabled=true;try{await action(b.dataset.act);}catch(err){alertUser(err.message);}finally{b.disabled=false;}});
$("upload").onchange=async e=>{try{const f=e.target.files[0];if(!f||f.size>100000)throw Error("请选择 100 KB 以内的 JSON 人物卡");let d=JSON.parse(await f.text());d=d.data||d;
 await api("card",{name:d.name,summary:d.summary||d.personality,prompt:d.prompt||[d.description,d.personality,d.mes_example].filter(Boolean).join("\n")});await refresh();alertUser("人物卡已导入");}catch(err){alertUser(err.message);}e.target.value="";};
document.querySelector(".brand").onclick=e=>{e.preventDefault();page="home";if(state)render();};
refresh().catch(e=>{$("main").textContent=e.message;$("status").textContent="控制台未授权";});
setInterval(async()=>{if(page==="home"&&state){try{await refresh();}catch(e){$("status").textContent="本地服务离线";}}},5000);

function wireVoicePacks(){
 for(const box of document.querySelectorAll("[data-voice-card]")){
  const card=box.dataset.voiceCard,status=box.querySelector("[role=status]");
  const show=d=>{status.textContent=d.files.length?"共 "+d.files.length+" 条 · "+d.files.join("、"):"语音包为空。开启发语音后仍会使用文字。";};
  box.ontoggle=async()=>{if(box.open)try{show(await api("voice-list",{card}));}catch(err){status.textContent=err.message;}};
  for(const input of box.querySelectorAll("input"))input.onchange=async()=>{
   let done=0;
   try{for(const file of input.files){
    if(!/\.(mp3|wav|ogg|amr|silk)$/i.test(file.name))continue;
    if(file.size>6*1024*1024)throw Error("单条语音超过 6 MiB");
    const audio=await new Promise((ok,fail)=>{const r=new FileReader();r.onload=()=>ok(r.result.split(",")[1]);r.onerror=()=>fail(Error("读取失败"));r.readAsDataURL(file);});
    show(await api("voice-import",{card,name:file.name,audio}));done++;
   }alertUser("已导入 "+done+" 条语音");}catch(err){status.textContent="已导入 "+done+" 条。"+err.message;}finally{input.value="";}
  };
 }
}
