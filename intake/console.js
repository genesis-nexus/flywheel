import { createBoard } from "/intake-board.js";
const $ = (q, root = document) => root.querySelector(q);
const form = $("#source");
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const options = rows => rows.map(([v,label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
const labels = {jira:["JQL","Ready status"],qmetry:["Configured collection","Ready status or ID"],issues:["Owner/repository","Ready label (optional)"],pr_review:["Pinned GitHub repository","Ready label"],issue_to_pr:["Pinned GitHub repository","Ready label"],dependabot:["Owner/repository","Severity (optional)"],scanning:["Owner/repository","Git ref (optional)"],projects:["Project node ID","Ready option"]};
let state, hub;
async function api(path, body) {
  const headers = {Authorization:"Bearer "+(sessionStorage.getItem("fw-token") || "")};
  const config = {headers};
  if (body !== undefined) {
    headers["Content-Type"]="application/json";
    Object.assign(config,{method:"POST",body:JSON.stringify(body)});
  }
  const res = await fetch(path, config);
  const obj = await res.json();
  if (!res.ok) throw Error(obj.error || "Request failed");
  return obj;
}
const intake = (action, body) => api("/api/intake/"+action, body);
function kindChanged() {
  const k = form.elements.kind.value;
  const issueRecipe = ["issue_to_pr","pr_review"].includes(k);
  for (const name of ["repository","selector"]) form.elements[name].readOnly = issueRecipe;
  for (const name of ["template","family","on_change"]) form.elements[name].disabled = issueRecipe;
  const cloud = form.elements.target.querySelector('option[value="fargate"]');
  if (cloud) cloud.disabled = issueRecipe;
  if (issueRecipe) {
    form.elements.template.value = k==="pr_review"?"hermes-pr-review":"hermes-coding";
    form.elements.repository.value = form.elements.selector.value = state.issue_repository || "";
    if (form.elements.target.value === "fargate") form.elements.target.value = "central";
    form.elements.on_change.value = "";
    form.elements.family.value = k==="pr_review"?"github-pr-review":"github-issue-to-pr";
  }
  $("#issue-setup").hidden = !issueRecipe || Boolean(state.issue_repository);
  $("#remote").hidden = k==="upload";
  $("#remote").disabled = k==="upload";
  $("#extra").hidden = k!=="projects";
  $("#ecosystem").hidden = k!=="dependabot";
  $("#tool").hidden = $("#rule").hidden = k!=="scanning";
  $("#status").hidden = k!=="projects";
  $("#criteria").hidden = k!=="jira";
  if (!labels[k]) return;
  [$("#selector-label").textContent,$("#ready-label").textContent] = labels[k];
  const p = ["jira","qmetry"].includes(k)?k:"github";
  $("#connection-note").hidden=state.connections.some(x=>x.provider===p);
  form.elements.connection.innerHTML = options(state.connections.filter(x=>x.provider===p).map(x=>[x.name,x.name]));
}
const button = (act,text) => `<button type="button" data-act="${act}">${text}</button>`;
function render() {
  const date = t => t ? new Date(t*1000).toLocaleString() : "Pending";
  $("#sources").innerHTML = state.sources.map(x=>{
    const s=x.spec;
    const upload = `<label>Evidence file<input type="file" accept=".xlsx,.xls,.csv,.doc,.docx,.pdf,.txt,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff"></label>
      <details><summary>Workbook mapping</summary><div class="grid">${["sheet","key","title","criteria"].map((v,i)=>`<label>${v}<input name="${v}" placeholder="${["First sheet","ID","Title","Criteria"][i]}"></label>`).join("")}</div></details>${button("upload","Import for review")}`;
    return `<article data-source="${esc(x.id)}"><strong class="metadata"><span>${esc(s.repository)}</span> <span>${esc(s.recipe==="issue-to-pr"?"GitHub issue to draft PR":s.recipe==="pr-review"?"GitHub pull request review":s.kind)}</span></strong>
    <small class="metadata"><span>${esc(s.selector)}</span> <span>Workflow ${esc(s.template)}</span> <span>${x.enabled?"Enabled":"Paused"}</span> <span>Reviewer ${esc(s.reviewer)}</span></small>
    <small class="metadata"><span>Last success ${esc(date(x.last_ok))}</span> ${s.kind==="upload"?"":`<span>Next pull ${esc(date(x.due))}</span>`}</small>
    <p>${esc(x.error)}</p>${button("toggle",x.enabled?"Pause":"Resume")}${s.kind==="upload"?upload:button("pull","Pull now")}</article>`;
  }).join("") || "<p>No configured sources.</p>";
  $("#items").innerHTML = state.items.map(r=>`<details class="panel" data-source="${esc(r.source)}" data-id="${esc(r.id)}">
    <summary>${esc(r.title)} <small>${esc(r.hold?"On hold":r.state)}</small></summary>${r.hold?`<p>Hold reason: ${esc(r.hold)}</p>`:""}<small>${esc(r.key)}</small>${!r.hold && r.state==="review" && state.sources.find(s=>s.id===r.source)?.spec.kind==="upload"?'<label><input type="checkbox" class="compose-pick"> Select for split or merge</label>':""}<pre>${esc(JSON.stringify(r.evidence,null,2))}</pre>
    ${r.evidence.file_id?button("file","Open original file"):""}
    ${!r.hold && ["baseline","queued","review"].includes(r.state)?`<label>Build brief<textarea>${esc(r.brief)}</textarea></label>${button("accept","Launch reviewed brief")}${button("skip","Skip")}`:`<pre>${esc(r.brief)}</pre>`}</details>`).join("") || "<p>No observations yet.</p>";
  $("#runs").innerHTML = state.runs.map(d=>{
    const src=state.items.find(i=>i.id===d.item);
    return `<details class="panel" data-id="${esc(d.id)}" data-source="${esc(src?.source)}"><summary>${esc(d.canonical)} <small>${esc(d.run||d.error||"Awaiting launch")}</small></summary>
      <small>Admitted by ${esc(d.actor)}</small><pre>${esc(d.brief)}</pre><details><summary>Captured source revision</summary><pre>${esc(JSON.stringify(JSON.parse(d.snapshot),null,2))}</pre></details>
      ${d.error?button("retry","Retry launch"):""}${d.run?button("run","Inspect run"):""}<pre class="result"></pre></details>`;
  }).join("") || "<p>No intake launches yet.</p>";
}
async function refresh() { state=await intake("state"); render(); }
function canEdit() { return ["admin","editor"].includes(hub?.user.role); }
const board = createBoard({api,intake,user:()=>hub?.user,editor:canEdit,
  refreshLegacy: async()=>{ if(canEdit())await refresh(); }});
async function showPage(page) {
  if(page!=="board" && !canEdit()) page="board";
  for(const panel of document.querySelectorAll("[data-view]")) panel.hidden=panel.dataset.view!==page;
  for(const tab of document.querySelectorAll("[data-page]")) {
    tab.hidden=!canEdit() && tab.dataset.page!=="board";
    if(tab.dataset.page===page)tab.setAttribute("aria-current","page");else tab.removeAttribute("aria-current");
  }
  if(page==="board") await board.refresh(true); else {await refresh();kindChanged();}
}
document.querySelector(".intake-nav").addEventListener("click",e=>{
  const page=e.target.closest("[data-page]")?.dataset.page;
  if(page)execute(()=>showPage(page));
});
async function start() {
  if (!sessionStorage.getItem("fw-token")) { $("#login").hidden=false; return; }
  try {
    const params=new URLSearchParams(location.search);
    if(params.has("receipt")){
      const origin=await api("/api/intake/origin/"+encodeURIComponent(params.get("receipt")));
      const heading=document.createElement("h2");heading.textContent="Captured source";
      const pre=document.createElement("pre");pre.textContent=JSON.stringify(origin,null,2);
      document.querySelector("main").append(heading,pre);$("#login").hidden=true;return;
    }
    hub=await api("/api/state");
    await showPage(params.has("workflow") && canEdit()?"sources":"board");
    $("#workspace").hidden=false; $("#login").hidden=true;
    if(!canEdit())return;
    if(!state)state={connections:[]};
    form.elements.template.innerHTML=options(hub.templates.map(t=>[t.id,t.workflow.name]));
    form.elements.reviewer.innerHTML=options(hub.reviewers.map(v=>[v,v]));
    const targets=[...(hub.user.has_central?["central"]:[]),...(hub.user.has_runner?["local"]:[]),...(hub.user.has_cloud?["fargate"]:[])];
    form.elements.target.innerHTML=options(targets.map(v=>[v,v])); kindChanged();
    if(params.has("workflow")){form.elements.template.value=params.get("workflow");$("#editor").open=true;
      if(["issue_to_pr","pr_review"].includes(params.get("source")))selectSource(params.get("source"));}
  } catch(e) { $("#message").textContent=e.message; $("#login").hidden=false; }
}
$("#login").onsubmit=async e=>{e.preventDefault();sessionStorage.setItem("fw-token",e.target.elements.token.value);await start();};
function selectSource(kind) {
  form.elements.kind.value = kind;
  if (["issue_to_pr","pr_review"].includes(kind)) {
    form.elements.ready.value = "flywheel-ready";
    form.elements.cap.value = "1";
    form.elements.automatic.value = "yes";
  } else if (["github-pr-review","github-issue-to-pr"].includes(form.elements.family.value)) {
    form.elements.family.value = form.elements.ready.value = "";
    form.elements.automatic.value = "";
    form.elements.cap.value = "10";
  }
  kindChanged();
}
form.elements.kind.onchange=()=>selectSource(form.elements.kind.value);
async function execute(fn) {
  try { $("#message").textContent="Working…"; await fn(); $("#message").textContent=""; }
  catch(e) { $("#message").textContent=e.message; }
}
form.onsubmit=e=>{e.preventDefault();const act=e.submitter.value;execute(async()=>{
  const spec=Object.fromEntries(new FormData(form));
  if(spec.kind==="projects")spec.project_fields=(spec.extra||"").split(",").map(v=>v.trim()).filter(Boolean);
  if(spec.kind==="dependabot" && spec.ecosystem)spec.filters={"package.ecosystem":spec.ecosystem};
  if(spec.kind==="scanning")spec.filters=Object.fromEntries(["tool","rule"].filter(k=>spec[k]).map(k=>[k,spec[k]]));
  spec.automatic=!!spec.automatic;spec.on_change=!!spec.on_change;
  const res=await intake(act,spec);
  if(act==="preview") $("#preview").textContent=`${res.matches} existing matches\nRun audience: ${res.audience.join(", ")}\n\n${res.sample.join("\n\n")}`;
  else { await refresh();$("#editor").open=false; }
});};
$("#refresh").onclick=()=>execute(refresh);
document.addEventListener("click",e=>{
  const act=e.target.dataset.act;if(!act)return;
  const section=e.target.closest("[data-source]");
  const {source,id}=section.dataset;
  execute(async()=>{
    const data={source,id};
    if(act==="upload"){
      const f=$("input[type=file]",section).files[0];if(!f || f.size>8388608)throw Error("Select a file of up to 8 MiB");
      data.name=f.name;
      data.bytes=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(",")[1]);r.onerror=reject;r.readAsDataURL(f);});
      data.options=Object.fromEntries([...section.querySelectorAll("input[name]")].map(i=>[i.name,i.value]));
    }
    if(["accept","skip","file"].includes(act)){
      const row=state.items.find(v=>v.id===id);
      Object.assign(data,{revision:row.revision,brief:$("textarea",section)?.value,hash:row.evidence.file_id});
    }
    if(act==="run"){
      const d=state.runs.find(x=>x.id===id);
      const r=await api("/api/runs/"+encodeURIComponent(d.run));
      $(".result",section).textContent=JSON.stringify({status:r.status,artifacts:r.artifacts,events:r.events},null,2);return;
    }
    const result=await intake(act,data);
    if(act==="file"){
      const link=document.createElement("a");link.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(result.bytes),c=>c.charCodeAt(0))]));link.download=result.name;link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);return;
    }
    await refresh();
  });
});
start();

$("#compose").onclick=()=>execute(async()=>{
  const picked=[...document.querySelectorAll(".compose-pick:checked")].map(el=>state.items.find(i=>i.id===el.closest("[data-id]").dataset.id));
  if(!picked.length||new Set(picked.map(i=>i.source)).size!==1)throw Error("Select items from one upload source");
  const parts=$("#parts").value.split(/^---$/m).map(x=>x.trim()).filter(Boolean);
  if(!parts.length)throw Error("Enter a new brief for review");
  await intake("compose",{source:picked[0].source,items:picked.map(i=>({id:i.id,revision:i.revision})),parts});
  $("#parts").value="";await refresh();
});
