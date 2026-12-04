export function extensionCatalog(root, {api,esc,editable,admin}) {
  const form = editable ? `<form data-import>
    <div class="hub-card-head"><h3>Import a GitHub package</h3></div>
    <label>GitHub repository or package link<input name="repo" required placeholder="owner/repository"></label>
    <label>Extension type<select name="kind"><option value="skill">Skill</option>${admin ? '<option value="plugin">Hermes plugin</option><option value="mcp">MCP server</option>' : ''}</select></label>
    <label>Install name<input name="name" required pattern="[a-z][a-z0-9_\\-]{0,47}" placeholder="code-review"></label>
    <label>Branch, tag or commit<input name="ref" placeholder="Default branch"></label>
    <label>Package directory<input name="directory" placeholder="skills/code-review"></label>
    <label data-extra="mcp" hidden>Server entry file<input name="entry" placeholder="server.py"></label>
    <label data-extra="plugin" hidden>Plugin toolset (optional)<input name="toolset" placeholder="calculator"></label>
    <button class="primary">Import revision</button></form>` : "";
  root.innerHTML = `${form}<p role="status" data-message></p><h3>Available revisions</h3>
    <p class="hint">Enable a revision for your next Hermes coding or PR review run. Executable plugins and MCP servers are imported by administrators.</p>
    <div class="hub-grid" data-list></div>`;
  const message=root.querySelector("[data-message]"), list=root.querySelector("[data-list]");
  async function refresh() {
    const rows=await api("extensions");
    list.innerHTML = rows.map(r=>`<article class="hub-card"><h3>${esc(r.name)}</h3>
      <p>${esc(({mcp:"MCP server",plugin:"Hermes plugin",skill:"Skill"})[r.kind])} · ${r.enabled ? "Enabled for my runs" : "Available"}</p>
      <a target="_blank" rel="noopener noreferrer" href="https://github.com/${esc(r.repo)}/tree/${esc(r.revision)}${r.directory ? "/"+r.directory.split("/").map(encodeURIComponent).join("/") : ""}">${esc(r.repo)} @ ${esc(r.revision.slice(0,12))}</a>
      ${editable ? `<button type="button" class="subtle" data-select="${esc(r.id)}" data-enabled="${r.enabled ? "1":"0"}">${r.enabled ? "Disable" : "Enable for my runs"}</button>` : ""}</article>`).join("") || '<p class="muted">No GitHub revisions imported yet.</p>';
  }
  const importer = root.querySelector("form");
  if (importer) {
    importer.elements.kind.onchange=()=>{
      for (const el of importer.querySelectorAll("[data-extra]")) el.hidden = el.dataset.extra!==importer.elements.kind.value;
      importer.elements.entry.required=importer.elements.kind.value==="mcp";
    };
    importer.onsubmit=async e=>{
      e.preventDefault();
      const button=importer.querySelector("button");
      if(button.disabled)return;
      button.disabled=true; message.textContent="Fetching and verifying the GitHub revision…";
      try {
        await api("extensions/import",Object.fromEntries(new FormData(importer)));
        await refresh(); message.textContent="Revision imported. Enable it to use it in your runs.";
      } catch(err){message.textContent=err.message;} finally {button.disabled=false;}
    };
  }
  list.onclick=async e=>{
    const button=e.target.closest("[data-select]");
    if (!button || button.disabled)return;
    button.disabled=true;
    try {
      await api("extensions/select",{id:button.dataset.select,enabled:button.dataset.enabled!=="1"});
      await refresh(); message.textContent="Selection saved for future runs.";
    } catch(err){message.textContent=err.message;button.disabled=false;}
  };
  refresh().catch(err=>{message.textContent=err.message;});
}

export function activityPanel(run) {
  return document.querySelector('meta[name="flywheel-extensions"]') &&
    ["hermes-coding","hermes-pr-review"].includes(run.template_id) ?
    '<section data-run-activity><h3>Agent activity</h3><p>Loading usage and tools…</p></section>' : "";
}

export function mountActivity(root,run,api,esc) {
  if (!root)return;
  const dialog=root.closest("dialog");
  const active=()=>root.isConnected && (!dialog || dialog.open);
  const number=n=>Number.isFinite(n) ? n.toLocaleString() : "Unreported";
  const labels={observer:"Observer connected",request:"Model request",response:"Model response",
    tool_start:"Tool started",tool_end:"Tool finished",skill:"Skill invoked",limit:"Activity limit reached"};
  const series=(pairs)=>pairs.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(number(v))}</dd></div>`).join("");
  function paint(a) {
    const u=a.usage;
    const expanded=root.querySelector("details")?.open || false;
    root.innerHTML=`<h3>Agent activity</h3>
      <p>${a.observed ? "Hermes observer connected." : (["running","queued"].includes(run.status) ? "Waiting for the Hermes observer." : "No Hermes observer receipt was recorded for this run.")}
      ${u.reported} of ${u.calls} model requests supplied a token total.${a.limited ? " Activity limit reached. Totals are partial." : ""}</p>
      ${u.calls ? `<meter class="usage-coverage" min="0" max="${u.calls}" value="${u.reported}" aria-label="Model requests with reported token totals">${u.reported} / ${u.calls}</meter>` : ""}
      <dl class="ledger">${series([["Reported tokens",u.total],["Input",u.input],["Output",u.output],
        ["Cache read",u.cached],["Cache write",u.cache_write],["Reasoning",u.reasoning],["Estimated input",u.estimate]])}</dl>
      <p class="hint">Usage is measured per model request. Estimates and token details are shown separately.</p>
      ${a.models.length ? `<h4>By attempt and model</h4><ul>${a.models.map(m=>`<li>Attempt ${m.attempt} · ${esc(m.model)} · ${number(m.total)} tokens · ${m.reported}/${m.calls} reported · ${m.failed} failed</li>`).join("")}</ul>` : ""}
      ${a.context && Object.values(a.context).some(n=>n!=null) ? `<h4>Largest observed request values</h4><dl class="ledger">${series([["Input tokens",a.context.input],["Estimated input tokens",a.context.estimate],["Messages",a.context.messages],["Tools offered",a.context.tools_offered],["Request characters",a.context.request_chars]])}</dl>` : ""}
      ${a.context && ["session_db_bytes","session_wal_bytes","memory_note_bytes","user_note_bytes"].some(k=>a.context[k]!=null) ? `<h4>Peak observed Hermes file sizes (bytes)</h4><dl class="ledger">${series([["Session SQLite",a.context.session_db_bytes],["SQLite write-ahead log",a.context.session_wal_bytes],["Agent memory file",a.context.memory_note_bytes],["User memory file",a.context.user_note_bytes]])}</dl>` : ""}
      <h4>Skills invoked</h4><p>${Object.entries(a.skills).map(([name,n])=>esc(name)+" × "+n).join(" · ") || "No skill invocations recorded."}</p>
      <h4>Tools used</h4>${Object.keys(a.tools).length ? `<ul>${Object.entries(a.tools).map(([name,t])=>`<li>${esc(name)} · ${t.calls} calls · ${t.failed} failed · ${t.running} awaiting completion${t.duration_ms==null ? "" : " · "+number(t.duration_ms)+" ms"}</li>`).join("")}</ul>` : "<p>No tool calls recorded.</p>"}
      ${a.extensions.length ? `<p class="hint">Extensions pinned for this run · ${a.extensions.map(p=>esc(p.name)+" @ "+esc(p.revision.slice(0,8))).join(" · ")}</p>` : ""}
      <details ${expanded?"open":""}><summary>Recent activity (${a.timeline.length})</summary><ol>${a.timeline.slice().reverse().map(e=>`<li>${esc(new Date(e.at*1000).toLocaleTimeString())} · Attempt ${e.attempt} · ${esc(labels[e.kind]||e.kind)} ${esc(e.name || "")} ${esc(e.status || "")}${e.total==null ? "" : " · "+number(e.total)+" tokens"}</li>`).join("")}</ol></details>`;
  }
  async function poll() {
    if (!active())return;
    try {const data=await api("runs/"+encodeURIComponent(run.id)+"/activity");if(active())paint(data);}
    catch(err){if(active())root.textContent=err.message;}
    if(active() && ["running","queued"].includes(run.status))setTimeout(poll,1800);
  }
  poll();
}
