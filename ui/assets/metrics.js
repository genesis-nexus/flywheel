export function mountMetrics(root,{api,esc,mountActivity}) {
  const num=n=>Number.isFinite(n)?n.toLocaleString():"Unreported";
  const bytes=n=>!Number.isFinite(n)?"Unreported":n<1024?n+" B":n<1048576?(n/1024).toFixed(1)+" KiB":(n/1048576).toFixed(1)+" MiB";
  const ms=(us)=>us==null?"Unreported":(us/1000).toLocaleString(undefined,{maximumFractionDigits:2})+" ms";
  const backend=b=>({sqlite:"SQLite",helix:"HelixDB",text:"Text",pgvector:"PostgreSQL / pgvector"})[b]||b;
  const operation=o=>({lookup:"Context lookup",context_map:"Source map",lesson_recall:"Lesson recall",
    read_lines:"Read lines",list_files:"List files",search:"Search",index_open:"Index sample",index_build:"Index build",index_reuse:"Index reuse"})[o]||o;
  const ledger=pairs=>`<dl class="ledger">${pairs.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>`;
  const table=(headers,rows)=>`<div class="metrics-scroll"><table><thead><tr>${headers.map(h=>`<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map(v=>`<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  root.innerHTML=`<div class="hub-toolbar"><label>Reporting window<select data-window>
    <option value="24">24 hours</option><option value="168">7 days</option><option value="720">30 days</option></select></label>
    <button class="subtle" data-refresh>Refresh metrics</button></div><p data-status role="status"></p>
    <section data-summary></section><section data-memory></section><section data-graph></section>
    <section data-agent></section><section><h3>Inspect a Hermes run</h3><label>Run<select data-run></select></label><div data-detail></div></section>`;
  const at=s=>new Date(s*1000).toLocaleString();
  const el=q=>root.querySelector(q), select=el("[data-run]");
  let runs=[],selected=null,seq=0,timer=null;
  function inspect() {
    const run=runs.find(r=>r.id===select.value);
    const key=run ? run.id+"/"+run.status : "";
    if(key===selected)return;
    selected=key;
    const detail=el("[data-detail]");
    detail.replaceChildren();
    if(run) {
      const panel=document.createElement("section");detail.append(panel);
      mountActivity(panel,run,api,esc);
    }
  }
  function paint(d) {
    const lookups=d.operations.filter(r=>!r.operation.startsWith("index_") && r.operation!=="context_map");
    const sum=(rows,k)=>rows.reduce((total,row)=>total+row[k],0);
    const calls=sum(lookups,"calls"),ok=calls-sum(lookups,"errors");
    const memory=el("[data-memory]"), lessons=d.lessons;
    el("[data-summary]").innerHTML=`<h3>Memory and context</h3>${d.collector!=="available" ? '<p role="alert">Context collector unavailable.</p>' :
      ledger([["Retrievals",num(calls)],["Successful retrievals with results",ok?(100*sum(lookups,"hits")/ok).toFixed(1)+"%":"No successful retrievals"],
        ["Mean retrieval latency",ms(calls?sum(lookups,"elapsed_us")/calls:null)],["Returned context",bytes(sum(d.operations,"context_bytes"))]])}
      ${d.operations.length ? table(["Backend","Operation","Calls","With results","Errors","Items","Mean","Slowest","Context","Truncated","Fallbacks"],d.operations.map(r=>[
        r.backend===r.requested?backend(r.backend):backend(r.requested)+" → "+backend(r.backend),operation(r.operation),num(r.calls),
        lookups.includes(r)?num(r.hits):"—",num(r.errors),lookups.includes(r)?num(r.items):"—",ms(r.elapsed_us/r.calls),ms(r.max_us),
        bytes(r.context_bytes),num(r.truncated),num(r.fallbacks)])) : '<p class="muted">No context operations recorded in this window.</p>'}
      ${d.operations.some(r=>r.budget_bytes) ? `<p>Byte-budgeted context · ${bytes(sum(d.operations,"budgeted_bytes"))} used of ${bytes(sum(d.operations,"budget_bytes"))} available across measured packets.</p>` : ""}
      ${d.operations.some(r=>r.token_packets) ? `<p>Token-budgeted context · ${num(sum(d.operations,"model_tokens"))} of ${num(sum(d.operations,"budget_tokens"))} tokens across ${num(sum(d.operations,"token_packets"))} packets.</p>` : ""}`;
    const recalls=lookups.filter(r=>r.operation==="lesson_recall");
    memory.innerHTML=`<h3>Workflow memory</h3>${lessons.status==="available"?ledger([["Active lessons",num(lessons.active)],["Embedded in current model",num(lessons.embedded)],
      ["Retired",num(lessons.retired)],["Active lesson text",bytes(lessons.note_bytes)],["Stored vectors",bytes(lessons.vector_bytes)]]):
      `<p>${lessons.status==="disabled"?"Workflow memory is disabled.":"Workflow memory inventory is unavailable."}</p>`}
      <p>${num(d.staged)} feedback records currently staged for delivery.</p>
      ${recalls.length?ledger([["Lexical candidates",num(sum(recalls,"lexical"))],["Vector candidates",num(sum(recalls,"semantic"))],
        ["Reinforced candidates",num(sum(recalls,"reinforced"))],["Embedding failures",num(sum(recalls,"embedding_errors"))]]):""}`;
    const peak=d.operations.map(r=>r.peak_rss).filter(Number.isFinite);
    el("[data-graph]").innerHTML=`<h3>Graph indexes</h3>${d.indexes.length?table(["Latest observed per backend","Index file bytes","Nodes","Edges","Files","Indexed lines","Observed"],
      d.indexes.map(r=>[backend(r.backend)+" · "+r.generation.slice(0,10),bytes(r.index_bytes),num(r.nodes),num(r.edges),num(r.files),num(r.lines),at(r.observed)])):
      '<p class="muted">No graph index observed in this window.</p>'}
      <p>Peak reporting process RAM across samples · ${bytes(peak.length?Math.max(...peak):null)}</p>`;
    const a=d.agent;
    el("[data-agent]").innerHTML=`<h3>Agent usage</h3>${ledger([["Reported tokens",num(a.tokens)],["Input",num(a.input_tokens)],
      ["Output",num(a.output_tokens)],["Estimated input",num(a.estimated)],["Tool calls",num(a.tools)],["Skill invocations",num(a.skills)]])}
      <p>${num(a.reported)} of ${num(a.requests)} observed model requests supplied a token total.${a.limited?" At least one worker reached its activity limit.":""}</p>`;
    const prev=select.value; runs=d.runs;
    select.innerHTML=runs.map(r=>`<option value="${esc(r.id)}">${esc(r.template_id)} · ${esc(at(r.created))} · ${esc(r.status)} · ${esc(r.id.slice(0,8))}</option>`).join("") || '<option>No visible Hermes runs</option>';
    select.disabled=!runs.length;
    if(runs.some(r=>r.id===prev))select.value=prev;
    inspect();
  }
  async function refresh() {
    clearTimeout(timer);
    const request=++seq;
    const status=el("[data-status]");
    status.textContent="Loading metrics…";
    try {
      const d=await api("metrics?hours="+el("[data-window]").value);
      if(!root.isConnected || request!==seq)return;
      paint(d);
      status.textContent="Activity from "+at(d.since)+" through "+at(d.until)+". Inventory reflects the latest observation.";
    } catch(e){if(root.isConnected && request===seq)status.textContent=e.message;}
    if(root.isConnected && request===seq)timer=setTimeout(()=>{if(root.isConnected)refresh();},30000);
  }
  select.onchange=inspect;
  el("[data-window]").onchange=refresh;
  el("[data-refresh]").onclick=refresh;
  refresh();
}
