import { buildEvidence } from "/assets/outcomes.js";
import { activityPanel, mountActivity } from "/assets/extensions.js";
const lanes = [
  ["backlog", "Backlog"], ["ready", "Ready"], ["active", "In progress"],
  ["review", "In review"], ["blocked", "Blocked"], ["done", "Done"]
];
const providers = {jira:"Jira",qmetry:"QMetry",pulls:"GitHub PR",issues:"GitHub issue",projects:"GitHub Project",
  dependabot:"Dependabot",scanning:"Code scanning",upload:"File"};
const $ = selector => document.querySelector(selector);
const clean = v => String(v ?? "").replace(/[&<>"']/g, ch =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);

export function createBoard({api, intake, user, editor, refreshLegacy}) {
  const grid = $("#task-grid"), dialog = $("#task-detail");
  const closed = new Set();
  let tasks = [], activeTask = null, pinnedRun = null, candidate = null, codingDigest = null;
  let serial = 0, signature = "", lastRead = 0, busy = false;
  const button = (act,label,primary=false) => `<button type="button" data-task-action="${act}" class="${primary?"primary-action":""}">${label}</button>`;
  const getUser = () => user()?.id;
  const shouldPoll = () => getUser() && !document.hidden && !$("#board-view").hidden && !$("#workspace").hidden;

  function card(t) {
    const index = Math.min(t.steps||0, (t.cursor??0)+1);
    const pct = t.lane==="done" ? 100 : Math.min(100,100*(t.cursor||0)/(t.steps||1));
    const step = t.steps ? `<small class="step-info">${t.lane==="done" ? "All "+t.steps+" steps complete" : "Step "+index+" of "+t.steps+(t.attempt>1?", attempt "+t.attempt:"")}</small><span class="step-bar" aria-hidden="true"><i style="width:${pct}%"></i></span>` : "";
    return `<button type="button" class="task-card ${t.lane}" data-task="${clean(t.id)}">
      <span class="task-key metadata"><span>${clean(providers[t.kind]||t.kind)}</span> <span>${clean(t.reference)}</span></span>
      <strong>${clean(t.title)}</strong><span class="card-state"><i></i>${clean(t.label)}</span>${step}</button>`;
  }

  function render() {
    const activeId = document.activeElement?.dataset.task;
    const search = $("#board-search").value.trim().toLowerCase();
    const groupBy = $("#board-group").value, status = $("#board-stage").value;
    const visible = tasks.filter(t =>
      (!t.archived || $("#board-archive").checked) && (!status || t.lane===status) &&
      [t.title,t.key,t.reference,t.repository,t.workflow,t.reviewer,t.kind,providers[t.kind]].join(" ").toLowerCase().includes(search));
    const groups = new Map();
    for(const t of visible) {
      const label = groupBy==="none" ? "All tasks" : String(t[groupBy]);
      if(!groups.has(label)) groups.set(label,[]);
      groups.get(label).push(t);
    }
    const heads = lanes.map(([key,label])=>`<div class="lane-head ${key}"><i></i>${label}<span>${visible.filter(t=>t.lane===key).length}</span></div>`).join("");
    const rows = [...groups.entries()].sort(([a],[b])=>a.localeCompare(b)).map(([label,items])=>{
      const cells = lanes.map(([lane,title])=>{
        const cards = items.filter(t=>t.lane===lane);
        return `<div class="swim-cell ${lane} ${cards.length?"":"empty-cell"}" role="group" aria-label="${title}"><span class="mobile-heading">${title} (${cards.length})</span>${cards.map(card).join("")}</div>`;
      }).join("");
      const key=groupBy+"/"+label;
      return `<details class="swim" data-group="${clean(key)}" ${closed.has(key)?"":"open"}><summary>${clean(label)}<span>${items.length} ${items.length===1?"task":"tasks"}</span></summary><div class="swim-cells">${cells}</div></details>`;
    }).join("");
    const empty = tasks.length ? "No tasks match these filters." : editor()
      ? "No intake tasks yet. Add a source to start tracking work."
      : "No intake runs are visible to your account yet.";
    const updates = tasks.filter(t => (t.issue_result || t.review_result) && (t.owner===getUser() || t.reviewer===getUser()) &&
      ["review","blocked","done"].includes(t.lane)).slice(0,5);
    const notices = updates.length ? '<section aria-label="Your issue updates"><h2>Your issue updates</h2>' +
      updates.map(t => {
        const checked = t.issue_result?.verified;
        const result = checked == null ? "" : checked ? " · Checks passed" : " · Checks failed";
        const pr = t.issue_result?.pr ? " #" + t.issue_result.pr : "";
        return `<button type="button" data-task="${clean(t.id)}">${clean(t.reference)} · ${clean(t.label + pr + result)}</button>`;
      }).join("") + '</section>' : "";
    grid.innerHTML = notices + `<div class="board-scroll"><div class="board-table"><div class="board-cols">${heads}</div>${rows}</div></div>`
      + (rows ? "" : `<p class="empty-board">${empty}</p>`);
    if(activeId) grid.querySelector(`[data-task="${CSS.escape(activeId)}"]`)?.focus({preventScroll:true});
  }

  async function refresh(force=false) {
    const request = ++serial;
    try {
      const data = await intake("board");
      if(request!==serial) return;
      const hash = JSON.stringify(data);
      const laneKeys = {"Blocked":"blocked","In review":"review","Done":"done"};
      tasks = data.map(t => t.build ? {...t, lane:laneKeys[t.build.lane] || t.lane} : t);
      if (activeTask?.build && dialog.open) {
        const next = tasks.find(t => t.id === activeTask.id);
        if (!next?.build) dialog.close();
        else if (JSON.stringify(next.build) !== JSON.stringify(activeTask.build)) openTask(next.id);
      }
      if(force || hash!==signature){signature=hash;render();}
      lastRead=Date.now();
      $("#board-health").textContent="Updated "+new Date(lastRead).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"});
    } catch(error) {
      if(request===serial) $("#board-health").textContent=(lastRead?"Showing last update. ":"")+error.message;
    }
  }

  function metadata(t) {
    const fields=[["Workflow",t.workflow],["Repository",t.repository],["Reviewer",t.reviewer],
      ["Source",t.reference],["Revision",t.revision],["Current step",t.step],["Hold reason",t.hold]];
    const sourceLink = t.link ? `<p><a href="${clean(t.link)}" target="_blank" rel="noopener noreferrer">Open source ↗</a></p>` : "";
    return "<dl>"+fields.filter(([,v])=>v).map(([k,v])=>`<dt>${k}</dt><dd>${clean(v)}</dd>`).join("")+"</dl>"+sourceLink;
  }

  async function openTask(id) {
    const t=tasks.find(x=>x.id===id);
    if(!t) return;
    activeTask=t; pinnedRun=null; candidate=null; codingDigest=null;
    $("#task-label").textContent=t.label;
    $("#task-title").textContent=t.title;
    $("#task-body").innerHTML=t.build ? buildEvidence(t.build,clean) : metadata(t);
    $("#task-error").textContent="";
    if(!dialog.open) dialog.showModal();
    try {
      let content="";
      const ownsRun = t.owner === getUser();
      let activityRun;
      if(t.build) {
        const b=t.build;
        if (ownsRun) activityRun = {id:b.operation_id,status:({active:"running",ready:"queued",review:"review",done:"completed",blocked:"failed"})[t.lane],
          workflow:{steps:[{name:"Build the change",adapter:"pilot-native"}]}};
        if(b.decision?.reviewer===getUser() && b.decision.state==="pending" &&
          b.head_sha && b.decision.head_sha===b.head_sha && b.validation?.head_sha===b.head_sha &&
          b.validation.verdict==="verified") content+=(b.memory_enabled ? '<label>Note for future builds<textarea id="board-note" maxlength="2000"></textarea></label>' : "")+button("approve-build","Approve revision",true)+button("reject-build","Reject revision");
      } else if(t.run) {
        const r = ownsRun ? await api("/api/runs/"+encodeURIComponent(t.run)) :
          {attempt:t.attempt,cursor:t.cursor,reviewer:t.reviewer,status:t.lane==="review"?"review":t.lane,artifacts:[]};
        if(activeTask!==t) return;
        pinnedRun=r;
        activityRun = {...r,id:t.run,template_id:r.template_id || (t.issue_result ? "hermes-coding" : t.review_result ? "hermes-pr-review" : null)};
        const artifact=r.artifacts[r.artifacts.length-1]?.artifact;
        if(t.issue_result) {
          const session = await api("/api/coding/"+encodeURIComponent(t.run));
          if(activeTask!==t) return;
          const result = session.candidate;
          if(result) {
            content+=`<h3>Independent tests · ${result.passed?"passed":"failed"}</h3><pre>${clean(result.output)}</pre>
              <h3>Candidate diff</h3><pre>${clean(result.patch)}</pre>`;
            if(session.can_publish) {
              codingDigest=result.digest;
              content+=button("publish","Open draft PR",true);
            }
          }
          content+=`<p>Accounted cost · ${clean(t.issue_result.accounted ?? 0)} cents</p>`;
          if(session.receipt) content+=`<p><a href="${clean(session.receipt.url)}" target="_blank" rel="noopener noreferrer">Open draft PR #${clean(session.receipt.number)}</a></p>`;
        } else if(artifact) content+=`<h3>${clean(artifact.label)}</h3><pre>${clean(artifact.body)}</pre>`;
        if(ownsRun) content+=`<details><summary>Run brief</summary><pre>${clean(r.brief)}</pre></details>
          <p><a href="/intake?receipt=${encodeURIComponent(t.receipt)}">View captured source</a></p>`;
        if(t.review_result) content+=`<p>Reviewed revision · ${clean(t.revision)} · Accounted cost · ${clean(t.review_result.accounted ?? 0)} cents</p>`;
        if(r.status==="review" && r.reviewer===getUser()) content+=`<h3>Review decision</h3><label>Reviewer note<textarea id="board-note" maxlength="2000"></textarea></label>${button("approve","Approve",true)}${button("revise","Request changes")}${button("reject","Reject")}`;
      } else if(t.receipt) {
        content+=`<p>${clean(t.error||t.label)}</p>`;
        if(t.error && editor() && t.owner===getUser()) content+=button("retry","Retry launch",true);
      } else if(editor() && t.owner===getUser()) {
        const legacy=await intake("state");
        if(activeTask!==t) return;
        candidate=legacy.items.find(i=>i.id===t.item);
        if(!candidate) throw Error("Task changed. Refresh the board.");
        if(t.hold) content+=button("release","Release hold",true);
        else {
          if(t.enabled && ["review","baseline","queued"].includes(candidate.state)) content+=
            `<label>Build brief<textarea id="board-brief">${clean(candidate.brief)}</textarea></label>${button("accept","Launch reviewed brief",true)}${button("skip","Skip task")}`;
          else content+=`<details><summary>Source brief</summary><pre>${clean(candidate.brief)}</pre></details>`;
          if(["ineligible","baseline","queued","review"].includes(candidate.state)) content+=
            `<details><summary>Put task on hold</summary><label>Reason<textarea id="board-reason" maxlength="500"></textarea></label>${button("hold","Save hold")}</details>`;
        }
      }
      if(activeTask===t && dialog.open) {
        $("#task-body").insertAdjacentHTML("beforeend",(activityRun ? activityPanel() : "") + content);
        if (activityRun) mountActivity($("#task-body [data-run-activity]"),activityRun,
          path=>api("/api/"+path),clean,{gateway:true,inspect:true});
      }
    } catch(e){if(activeTask===t) $("#task-error").textContent=e.message;}
  }

  $("#task-body").addEventListener("click",async e=>{
    const action=e.target.closest("[data-task-action]")?.dataset.taskAction;
    if(!action||!activeTask||busy)return;
    busy=true;
    const t=activeTask;
    try {
      if(action==="approve-build" || action==="reject-build"){
        await api("/api/builds/"+encodeURIComponent(t.build.operation_id)+"/decision",{
          head_sha:t.build.head_sha,note:$("#board-note")?.value || "",decision:action==="approve-build"?"approved":"rejected"});
      } else if(action==="publish" && codingDigest){
        await api("/api/coding/"+encodeURIComponent(t.run)+"/publish",{attempt:pinnedRun.attempt,digest:codingDigest});
      } else if(["approve","revise","reject"].includes(action)){
        await api("/api/runs/"+encodeURIComponent(t.run)+"/decision",{attempt:pinnedRun.attempt,cursor:pinnedRun.cursor,
          decision:action,note:$("#board-note").value});
      } else {
        await intake(action,{source:t.source,id:action==="retry"?t.receipt:t.item,revision:candidate?.revision,
          brief:$("#board-brief")?.value,reason:$("#board-reason")?.value});
      }
      dialog.close();
      await refresh(true);
      await refreshLegacy();
    } catch(err){$("#task-error").textContent=err.message;}
    finally{busy=false;}
  });
  grid.addEventListener("click", e=>{const id=e.target.closest("[data-task]")?.dataset.task;if(id)openTask(id);});
  grid.addEventListener("toggle",e=>{
    if(e.target.matches(".swim")) {
      const key=e.target.dataset.group;
      if(e.target.open) closed.delete(key);else closed.add(key);
    }
  },true);
  $("#close-task").onclick=()=>dialog.close();
  dialog.addEventListener("close",()=>{const id=activeTask?.id;activeTask=null;if(id)grid.querySelector(`[data-task="${CSS.escape(id)}"]`)?.focus();});
  $("#board-stage").insertAdjacentHTML("beforeend",lanes.map(([v,l])=>`<option value="${v}">${l}</option>`).join(""));
  for(const id of ["board-search","board-group","board-stage","board-archive"]) $("#"+id).addEventListener("input",render);
  $("#board-refresh").onclick=()=>refresh(true);
  document.addEventListener("visibilitychange",()=>{if(shouldPoll())refresh();});
  let polling=false;
  setInterval(async()=>{
    if(shouldPoll()&&!polling){polling=true;try{await refresh();}finally{polling=false;}}
  },5000);
  return {refresh};
}
