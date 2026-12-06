const cloudPresets={
 openai:["OpenAI","https://api.openai.com/v1"],
 claude:["Claude","https://api.anthropic.com/v1"],
 deepseek:["DeepSeek","https://api.deepseek.com"],
 gemini:["Gemini","https://generativelanguage.googleapis.com/v1beta/openai"],
 custom:["自定义服务",""]
};
const discoveredModels=new Map();
function connectionKey(kind,config){return JSON.stringify([kind,config[kind+"_base"],config[kind+"_protocol"]||"auto",state.epoch]);}
function modelChoices(kind){
 if(kind==="membership")return Object.keys(state.catalog);
 return discoveredModels.get(connectionKey(kind,state.config))||[];
}
function localModels(services,base){
 const clean=s=>(s||"").trim().replace(/\/+$/,"");
 return [...new Set(services.filter(v=>!base||clean(v.base)===clean(base)||clean(v.base)===clean(base)+"/v1").flatMap(v=>v.models))];
}
async function loadCardModels(kind){
 if(kind==="membership")return;
 const list=$("models"),key=connectionKey(kind,state.config);
 if(!list||discoveredModels.has(key))return;
 try{
  const r=await api("models",{provider:kind});
  const models=kind==="local"?localModels(r.services,state.config.local_base):r.models;
  if(models.length)discoveredModels.set(key,models);
  if(list===$("models")&&$("provider")?.value===kind)list.innerHTML=models.map(v=>'<option value="'+escape(v)+'">').join("");
 }catch{/* A manual model ID also works on services without a discovery endpoint. */}
}
function wireConnections(){
 $("bot").parentElement.insertAdjacentHTML("beforeend",'<button type="button" id="readBot">从本机适配器读取</button>');
 $("readBot").onclick=async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await api("identify-qq",{http:$("http").value,http_token:$("http_token").value});$("bot").value=r.bot;alertUser("已读取当前 QQ，保存设置后生效");}
  catch(err){alertUser(err.message);}finally{button.disabled=false;}
 };
 const container=$("token_limit").closest("section");
 container.insertAdjacentHTML("beforeend",'<h3>连接检测</h3><div class="fields">'+select("检测对象","probeKind",{local:"本地模型",api:"云端 API"},"local")+'<label>测试模型<input id="probeModel" list="probeIds"><datalist id="probeIds"></datalist></label></div><div class="actions"><button id="scanModels">读取模型列表</button><button id="tryModel">测试文本连接（可能计费）</button></div><div id="foundServices"></div><p id="probeStatus" role="status"></p><p id="memberState" role="status">正在检查本机 Codex 登录…</p>');
 const status=$("probeStatus"),member=$("memberState"),found=$("foundServices");
 let revision=0;
 const draft=kind=>({provider:kind,[kind+"_base"]:$(kind+"_base").value.trim(),[kind+"_protocol"]:$(kind+"_protocol").value,[kind+"_key"]:$(kind+"_key").value});
 const setModels=models=>{
  $("probeIds").innerHTML=models.map(name=>'<option value="'+escape(name)+'">').join("");
  if(!models.includes($("probeModel").value))$("probeModel").value=models[0]||"";
 };
 async function scan(){
  const rev=++revision,kind=$("probeKind").value,d=draft(kind);
  found.replaceChildren();status.textContent="正在读取服务的模型目录…";
  try{
   const r=await api("models",d);
   if(!status.isConnected||rev!==revision)return;
   if(kind==="local"){
    for(const service of r.services){
     const button=document.createElement("button");
     button.textContent=service.base+" · "+service.models.length+" 个模型";
     button.onclick=()=>{
      if($("local_base").value!==service.base)$("local_key").value="";
      $("local_base").value=service.base;$("local_protocol").value=service.protocol;
      setModels(service.models);status.textContent="已选中服务。保存连接设置后会用于对话卡。";
     };found.append(button);
    }
    const names=localModels(r.services,d.local_base);
    setModels(names);status.textContent=r.services.length?"检测到 "+r.services.length+" 个本地服务。点击地址可固定使用。":"未检测到服务。启动本地推理服务，或填写自己的回环地址再试。";
   }else{setModels(r.models);status.textContent="此服务返回 "+r.models.length+" 个模型，请选择支持聊天的模型。";}
  }catch(err){if(status.isConnected&&rev===revision){setModels([]);status.textContent=err.message;}}
 }
 $("preset").onchange=e=>{
  const base=cloudPresets[e.target.value][1];$("api_base").value=base;$("api_key").value="";
  $("api_protocol").value=e.target.value==="claude"?"anthropic":e.target.value==="custom"?"auto":"openai";
  $("probeKind").value="api";revision++;found.replaceChildren();setModels([]);status.textContent="填写自己的 API 密钥，再读取模型列表。";
 };
 for(const kind of ["api","local"])$(kind+"_base").addEventListener("input",()=>{$(kind+"_key").value="";revision++;found.replaceChildren();setModels([]);});
 $("probeKind").onchange=()=>{revision++;found.replaceChildren();setModels([]);status.textContent="";};
 $("scanModels").onclick=scan;
 $("tryModel").onclick=async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await api("probe-model",{...draft($("probeKind").value),model:$("probeModel").value.trim()});status.textContent=r.message;}
  catch(err){status.textContent=err.message;}finally{button.disabled=false;}
 };
 api("member-status",{}).then(r=>member.textContent=r.message).catch(err=>member.textContent=err.message);
 scan();
}
