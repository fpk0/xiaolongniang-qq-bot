/* Offline catalog, verified 2026-12-03. The deployed adapters should use the
   connected engine's advertised capabilities when those become available. */
(() => {
  "use strict";
  const labels = new Map(Object.entries({
    default: "模型默认", none: "关闭", off: "关闭", on: "开启", minimal: "最低",
    low: "低", medium: "中", high: "高", xhigh: "极高", max: "Max", ultra: "Ultra"
  }));
  const catalog = {membership: new Map(), deepseek: new Map(), openai: new Map(), local: new Map()};
  function register(connection, ids, levels, defaultLevel, source) {
    const capability = Object.freeze({known:true, levels:Object.freeze(levels), defaultLevel, source});
    for (const id of ids) catalog[connection].set(id, capability);
  }

  register("deepseek", ["deepseek-flash","deepseek-v4-pro"], ["none","low","high","max"], "high",
    "https://api-docs.deepseek.com/api/create-chat-completion/");
  register("openai", ["gpt-5.4","gpt-5.4-2026-03-05"], ["none","low","medium","high","xhigh"], "none",
    "https://developers.openai.com/api/docs/models/gpt-5.4");
  register("openai", ["gpt-4.1","gpt-4.1-2025-04-14"], [], null,
    "https://developers.openai.com/api/docs/models/gpt-4.1");
  register("local", ["gpt-oss:20b","gpt-oss:120b"], ["low","medium","high"], "medium",
    "https://docs.ollama.com/capabilities/thinking");

  const unknown = Object.freeze({known:false,levels:Object.freeze([]),defaultLevel:null,source:""});
  const endpoints = new Map([
    ["https://api.deepseek.com","deepseek"], ["https://api.deepseek.com/v1","deepseek"],
    ["https://api.openai.com","openai"], ["https://api.openai.com/v1","openai"]
  ]);
  function directory(provider, apiBase) {
    if (provider === "membership" || provider === "local") return catalog[provider];
    if (provider !== "api" || typeof apiBase !== "string") return;
    const connection = endpoints.get(apiBase.trim().replace(/\/+$/, ""));
    return catalog[connection];
  }
  function describe(provider, model, apiBase) {
    return directory(provider,apiBase)?.get(String(model ?? "").trim()) || unknown;
  }
  function normalize(provider,model,effort,apiBase) {
    return describe(provider,model,apiBase).levels.includes(effort) ? effort : "default";
  }
  function resolve(settings, scope = {}) {
    const provider = scope.provider || settings.provider;
    const model = scope.model || (provider === settings.provider ? settings.model : "") || "";
    const effort = normalize(provider,model,scope.effort ?? settings.effort,settings.api_base);
    return {provider,model,effort};
  }
  window.xiaolongniangReasoning = Object.freeze({
    describe, normalize, resolve,
    models(provider,apiBase) { return Array.from(directory(provider,apiBase)?.keys() || []); },
    label(level) { return labels.get(level) || String(level ?? ""); }
  });
})();
