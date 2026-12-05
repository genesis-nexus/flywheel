import { createBoard } from "/intake-board.js";
const $ = (q, root = document) => root.querySelector(q);
const form = $("#source");
const connectionForm = $("#connection-editor");
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const options = rows => rows.map(([v,label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
const labels = {jira:["JQL","Ready status"],qmetry:["Configured collection","Ready status or ID"],issues:["Owner/repository","Ready label (optional)"],pr_review:["Pinned GitHub repository","Ready label"],issue_to_pr:["Pinned GitHub repository","Ready label"],dependabot:["Owner/repository","Severity (optional)"],scanning:["Owner/repository","Git ref (optional)"],projects:["Project node ID","Ready option"]};
const providerFor = kind => ["jira","qmetry","upload"].includes(kind) ? kind : "github";
const providerNames = {github:"GitHub", jira:"Jira Cloud", qmetry:"QMetry"};
let state, hub, recipe;
let editingConnection, connectionTrigger;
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
  const remote = k !== "upload";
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
  $("#upload-guidance").hidden = remote;
  for (const id of ["remote","poll-settings"]) {
    const fields = $("#"+id);
    fields.hidden = fields.disabled = !remote;
  }
  $("#source-connection-field").hidden = !remote;
  form.elements.connection.disabled = !remote;
  $("#launch-mode").hidden = !remote;
  form.elements.automatic.disabled = !remote;
  $("#extra").hidden = k!=="projects";
  $("#ecosystem").hidden = k!=="dependabot";
  $("#tool").hidden = $("#rule").hidden = k!=="scanning";
  $("#status").hidden = k!=="projects";
  $("#criteria").hidden = k!=="jira";
  form.elements.selector.required = remote && !issueRecipe;
  form.elements.ready.required = k==="jira" || issueRecipe;
  if (!labels[k]) {
    $("#connection-needed").hidden = true;
    return;
  }
  [$("#selector-label").textContent,$("#ready-label").textContent] = labels[k];
  form.elements.selector.placeholder = k==="jira" ? "issuetype = Story" : ["issues","dependabot","scanning"].includes(k) ? "owner/repository" : "";
  form.elements.ready.placeholder = k==="jira" ? "Ready for development" : "";
  const provider = providerFor(k);
  const connections = state.connections.filter(x=>x.provider===provider);
  const canAdd = state.manage_connections && ["github","jira"].includes(provider);
  $("#connection-needed").hidden = connections.length > 0;
  $("#connection-note").textContent = canAdd ? `Connect ${providerNames[provider]} to read from this source.`
    : "Ask your workspace operator to add a matching connection profile.";
  const add = $("#add-source-connection");
  add.hidden = !canAdd || connections.length > 0;
  add.textContent = `Add ${providerNames[provider]} connection`;
  const select = form.elements.connection;
  const selected = select.value;
  select.innerHTML = options(connections.length ? connections.map(x=>[x.name,x.label || x.name]) : [["","No connection available"]]);
  if (connections.some(x=>x.name===selected)) select.value = selected;
}
function renderConnections() {
  $("#add-connection").hidden = !state.manage_connections;
  $("#connections-panel").hidden = !state.manage_connections && !state.connections.length;
  $("#connection-empty").hidden = state.connections.length > 0;
  $("#connection-list").innerHTML = state.connections.map(connection=>{
    const scope = connection.resources?.join(", ") || connection.projects?.join(", ") || "Launcher profile";
    return `<li><div><strong>${esc(connection.label || connection.name)}</strong>
      <small>${esc(providerNames[connection.provider] || connection.provider)} · ${esc(scope)}</small></div>
      ${connection.label ? `<button type="button" class="secondary" data-edit-connection="${esc(connection.name)}" aria-label="Edit ${esc(connection.label)}">Edit</button>` : ""}</li>`;
  }).join("");
}
function connectionProviderChanged() {
  const github = connectionForm.elements.provider.value==="github";
  for (const [id, active] of [["github-connection-fields",github],["jira-connection-fields",!github]]) {
    const fields = $("#"+id);
    fields.hidden = fields.disabled = !active;
  }
  $("#connection-token-label").textContent = github ? "Personal access token" : "API token";
  $("#connection-token-help").textContent = editingConnection
    ? "Leave blank to keep the saved token."
    : github ? "Use a repository-scoped token with read access to issues and metadata."
      : "Use an API token for this Atlassian account.";
}
function openConnection(trigger, provider, connection) {
  if ($("#save-connection").disabled) return;
  if (!connectionForm.hidden) {
    $("#connection-form-title").focus();
    return;
  }
  connectionTrigger = trigger;
  editingConnection = connection?.name;
  connectionForm.reset();
  const controls = connectionForm.elements;
  controls.provider.value = provider;
  $("#connection-providers").disabled = Boolean(connection);
  controls.name.value = connection?.label || "";
  controls.token.required = !connection;
  controls.repositories.value = connection?.resources?.join(", ") || "";
  controls.site.value = connection?.site || "";
  controls.email.value = connection?.email || "";
  controls.projects.value = connection?.projects?.join(", ") || "";
  controls.cloud_id.value = connection?.cloud_id || "";
  $("#connection-audience").innerHTML = hub.reviewers.filter(id=>id!==hub.user.id).map(id=>
    `<label><input type="checkbox" name="audience" value="${esc(id)}"${connection?.audience.includes(id) ? " checked" : ""}> ${esc(id)}</label>`
  ).join("");
  $("#connection-reviewers").hidden = !$("#connection-audience").childElementCount;
  $("#connection-form-title").textContent = connection ? "Edit connection" : "Add connection";
  $("#connection-error").textContent = "";
  $("#connection-status").textContent = "";
  connectionProviderChanged();
  $("#editor").hidden = true;
  connectionForm.hidden = false;
  $("#add-connection").setAttribute("aria-expanded", "true");
  (connection ? controls.name : connectionForm.querySelector("[name=provider]:checked")).focus();
}
function closeConnection() {
  connectionForm.reset();
  connectionForm.hidden = true;
  $("#editor").hidden = false;
  $("#add-connection").setAttribute("aria-expanded", "false");
}
$("#add-connection").onclick = e=>openConnection(e.currentTarget, "github");
$("#add-source-connection").onclick = e=>openConnection(e.currentTarget, providerFor(form.elements.kind.value));
$("#connection-list").onclick = e=>{
  const button = e.target.closest("[data-edit-connection]");
  if (!button) return;
  const connection = state.connections.find(x=>x.name===button.dataset.editConnection);
  openConnection(button, connection.provider, connection);
};
$("#cancel-connection").onclick = ()=>{
  closeConnection();
  (connectionTrigger?.isConnected && !connectionTrigger.hidden ? connectionTrigger : $("#add-connection")).focus();
};
$("#connection-providers").onchange = ()=>{
  connectionForm.elements.token.value = "";
  $("#connection-error").textContent = "";
  connectionProviderChanged();
};
connectionForm.onsubmit = async e=>{
  e.preventDefault();
  const fields = new FormData(connectionForm);
  const payload = {...Object.fromEntries(fields), id:editingConnection,
    provider:connectionForm.elements.provider.value, audience:fields.getAll("audience")};
  const save = $("#save-connection");
  const cancel = $("#cancel-connection");
  save.disabled = cancel.disabled = true;
  save.textContent = "Saving…";
  $("#connection-error").textContent = "";
  try {
    const result = await intake("save-connection",payload);
    connectionForm.elements.token.value = "";
    closeConnection();
    $("#connection-status").textContent = "Connection saved.";
    await refresh();
    clearSourceFeedback();
    if (editingConnection) {
      kindChanged();
      $("#add-connection").focus();
      return;
    }
    if (providerFor(form.elements.kind.value)!==payload.provider) selectSource(payload.provider==="github" ? "issues" : "jira");
    else kindChanged();
    form.elements.connection.value = result.name;
    const connection = state.connections.find(x=>x.name===result.name);
    const [repository] = connection?.resources || [];
    if (connection?.resources?.length===1 && form.elements.kind.value==="issues") {
      form.elements.selector.value ||= repository;
      form.elements.repository.value ||= repository;
    }
    form.elements.connection.focus();
  } catch (error) {
    if (connectionForm.hidden) $("#connection-status").textContent = "Connection saved. Reopen Sources to refresh the list.";
    else {
      $("#connection-error").textContent = error.message;
      $("#connection-error").scrollIntoView({block:"nearest"});
    }
  } finally {
    save.disabled = cancel.disabled = false;
    save.textContent = "Save connection";
  }
};
const button = (act,text) => `<button type="button" data-act="${act}">${text}</button>`;
function render() {
  renderConnections();
  const date = t => t ? new Date(t*1000).toLocaleString() : "Pending";
  $("#sources").innerHTML = state.sources.map(x=>{
    const s=x.spec;
    const upload = `<div class="form-fields form-fields--single"><label>Evidence file<input class="file-picker" type="file" accept=".xlsx,.xls,.csv,.doc,.docx,.pdf,.txt,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff"></label></div>
      <details class="form-disclosure"><summary>Workbook mapping</summary><div class="form-fields">${["sheet","key","title","criteria"].map((v,i)=>`<label>${["Worksheet","ID column","Title column","Criteria column"][i]}<input name="${v}" placeholder="${["First sheet","ID","Title","Criteria"][i]}"></label>`).join("")}</div></details>
      <button type="button" class="primary" data-act="upload">Import for review</button>`;
    const kind = s.recipe==="issue-to-pr" ? "GitHub issue to draft PR" : s.recipe==="pr-review" ? "GitHub pull request review" :
      {upload:"Uploaded definitions",issues:"GitHub issues",jira:"Jira stories",qmetry:"QMetry",projects:"GitHub Projects",
        dependabot:"Dependabot alerts",scanning:"Code scanning alerts"}[s.kind] || s.kind;
    const workflow = hub.templates.find(template=>template.id===s.template)?.workflow.name || s.template;
    return `<article class="source-entry" data-source="${esc(x.id)}">
    <div class="source-entry-title"><strong>${esc(s.repository)}</strong><span data-source-status="${x.enabled?"enabled":"paused"}">${x.enabled?"Enabled":"Paused"}</span></div>
    <small>${esc(kind)} · ${esc(workflow)}</small><small>Reviewer ${esc(s.reviewer)}</small>
    ${s.kind==="upload"?"":`<small>Last success ${esc(date(x.last_ok))}</small><small>Next pull ${esc(date(x.due))}</small>`}
    <p class="form-error">${esc(x.error)}</p>
    <div class="source-entry-actions"><button type="button" class="secondary" data-act="toggle">${x.enabled?"Pause":"Resume"}</button>
    ${s.kind==="upload"?"":'<button type="button" class="secondary" data-act="pull">Pull now</button>'}</div>
    ${s.kind==="upload"?upload:""}</article>`;
  }).join("") || '<p class="form-description">No configured sources. Enabled sources appear here.</p>';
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
    const runnerNames = {central:"Central runner",local:"My local runner",fargate:"AWS Fargate"};
    form.elements.target.innerHTML=options(targets.map(v=>[v,runnerNames[v]])); kindChanged();
    if(params.has("workflow")){form.elements.template.value=params.get("workflow");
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
$("#schedule-mode").onchange = e=>{
  const daily = e.target.value==="daily";
  $("#interval-settings").hidden = form.elements.minutes.disabled = daily;
  for (const field of form.querySelectorAll("[data-daily]")) {
    field.hidden = field.querySelector("input").disabled = !daily;
  }
};
form.addEventListener("invalid", e=>{
  const advanced = e.target.closest("#source-options");
  if (advanced) advanced.open = true;
},true);
function clearSourceFeedback() {
  $("#preview").hidden = true;
  $("#source-error").textContent = "";
}
form.addEventListener("input", clearSourceFeedback);
async function execute(fn) {
  try { $("#message").textContent="Working…"; await fn(); $("#message").textContent=""; }
  catch(e) { $("#message").textContent=e.message; }
}
function setRecipe(value) {
  recipe = value;
  const fields = $("#recipe-fields");
  fields.hidden = fields.disabled = !value;
  form.querySelector('[value="preview"]').textContent = value ? "Preview sample event" : "Preview";
  form.querySelector('[value="create"]').textContent = value ? "Import paused source" : "Enable source";
  if (value) {
    selectSource(value.trigger);
    form.elements.template.value = value.template;
    $("#recipe-budget").max = $("#recipe-budget").value = value.max_budget_cents;
    $("#recipe-description").textContent = "Workflow " + value.template + " · Runtimes " + value.adapters.join(", ");
  }
  form.elements.kind.disabled = Boolean(value);
  form.elements.template.disabled = Boolean(value) || ["issue_to_pr","pr_review"].includes(form.elements.kind.value);
  clearSourceFeedback();
}
$("#recipe-file").onchange = async event => {
  const file = event.target.files[0];
  setRecipe(null);
  if (!file) return;
  try {
    if (file.size > 65536) throw Error("Choose a recipe smaller than 64 KiB");
    const value = JSON.parse(await file.text());
    if (value.format !== "flywheel.recipe.v1" || !Array.isArray(value.adapters) ||
        !Array.from(form.elements.kind.options).some(o=>o.value === value.trigger) ||
        !hub.templates.some(t=>t.id === value.template)) throw Error("Choose a recipe for an installed workflow");
    setRecipe(value);
  } catch (error) {
    event.target.value = "";
    $("#source-error").textContent = error.message;
  }
};
$("#clear-recipe").onclick = () => { $("#recipe-file").value = ""; setRecipe(null); };
form.onsubmit=async e=>{
  e.preventDefault();
  const submit = e.submitter;
  const act = submit.value;
  const spec=Object.fromEntries(new FormData(form));
  const submittedFields = JSON.stringify(spec);
  if(spec.kind==="projects")spec.project_fields=(spec.extra||"").split(",").map(v=>v.trim()).filter(Boolean);
  if(spec.kind==="dependabot" && spec.ecosystem)spec.filters={"package.ecosystem":spec.ecosystem};
  if(spec.kind==="scanning")spec.filters=Object.fromEntries(["tool","rule"].filter(k=>spec[k]).map(k=>[k,spec[k]]));
  spec.automatic=!!spec.automatic;spec.on_change=!!spec.on_change;
  const buttons = [...form.querySelectorAll('button[type="submit"]')];
  const label = submit.textContent;
  const preview = $("#preview");
  const error = $("#source-error");
  error.textContent = "";
  buttons.forEach(button=>{ button.disabled = true; });
  submit.textContent = act==="preview" ? "Checking…" : "Enabling…";
  preview.hidden = true;
  try {
    if (recipe) {
      const bindings = {...spec, template:recipe.template, kind:recipe.trigger, budget_cents:Number($("#recipe-budget").value)};
      const result = await intake(act==="preview" ? "preview-recipe" : "import-recipe",
        {recipe, bindings, sample:$("#recipe-sample").value});
      if (act==="preview") {
        preview.innerHTML = `<strong>Proposed run for ${esc(result.repository)}</strong>
          <p>Reviewer ${esc(result.reviewer)} · ${esc(result.target)} runner · Budget ${esc(result.budget_cents)} cents</p>
          <p>Runtimes ${esc(result.adapters.join(", "))}${result.connection ? " · " + esc(result.connection) : ""}</p>
          <pre>${esc(result.brief)}</pre>`;
        preview.hidden = false;
      } else {
        $("#connection-status").textContent = "Recipe imported. Resume the source when ready.";
        await refresh();
      }
      return;
    }
    const result = await intake(act,spec);
    if(act==="preview"){
      if (JSON.stringify(Object.fromEntries(new FormData(form))) !== submittedFields) return;
      preview.innerHTML = `<strong>${esc(result.matches)} existing ${result.matches === 1 ? "match" : "matches"}</strong>
        <p class="form-description">Run audience · ${esc(result.audience.join(", "))}</p>
        ${result.sample.length ? `<details class="form-disclosure"><summary>Preview matching work</summary>
          ${result.sample.map(sample=>`<pre>${esc(sample)}</pre>`).join("")}</details>` : ""}`;
      preview.hidden = false;
      preview.scrollIntoView({block:"nearest"});
    } else {
      $("#connection-status").textContent = "Source enabled.";
      await refresh().catch(()=>{
        $("#connection-status").textContent = "Source enabled. Reopen Sources to refresh the list.";
      });
      $("#connected-sources-title").focus();
    }
  } catch (failure) {
    error.textContent = failure.message;
    error.scrollIntoView({block:"nearest"});
  } finally {
    buttons.forEach(button=>{ button.disabled = false; });
    submit.textContent = label;
  }
};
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
