// The backend supplies an authorized owner or current-review projection.
export function buildEvidence(build, esc) {
  const proof = build.validation?.head_sha === build.head_sha ? build.validation : null;
  const decision = build.decision || {};
  const fields = [
    ["Source revision", [build.source_id, build.source_revision].filter(Boolean).join(" · ")],
    ["Repository", build.repository],
    ["Publication audience", build.publication_audience?.replaceAll("_", " ")],
    ["Base commit", build.base_sha], ["Proposed commit", build.head_sha],
    ["Validation", proof ? proof.summary : "Current revision needs validation"],
    ["Checks at revision", build.check_head],
    ...(build.checks || []).map(c => [c.name, c.conclusion || c.status]),
    ...(build.followups || []).map(f => ["Follow-up " + f.round, f.state + " · " + f.head]),
    ["Follow-up action", build.followup_action],
    ["Reviewer", decision.reviewer], ["Decision", decision.state],
    ["Draft PR", build.draft_pr_number ? "#" + build.draft_pr_number : null],
    ["Reported spend", Number.isInteger(build.reported_cents) ? (build.reported_cents / 100).toFixed(2) + " USD" : null],
    ["Reservation", Number.isInteger(build.reserved_cents) ? (build.reserved_cents / 100).toFixed(2) + " USD" : null],
  ];
  const criteria = (build.criteria || []).map(c => `<li>${esc(c.assertion)}</li>`).join("");
  return `<section class="build-evidence" aria-label="Repository build evidence">
    ${build.operator_action ? `<p role="status"><strong>Next action</strong> · ${esc(build.operator_action)}</p>` : ""}
    <dl>${fields.filter(([,v]) => v).map(([key,v]) => `<dt>${key}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${criteria ? `<h3>Acceptance criteria</h3><ul>${criteria}</ul>` : ""}</section>`;
}

export function readOutcomeRoute(hash) {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const [section, owner, name, pull, num, ...extra] = path.split("/");
  if (section !== "outcomes") return null;
  let repo = "", pr = null;
  if (owner === "~" && name === undefined) repo = "~";
  else if (owner !== undefined) {
    if (!/^[a-z0-9-]{1,100}$/i.test(owner) || !/^[a-z0-9._-]{1,100}$/i.test(name || "") || name === "." || name === "..") return {invalid:true};
    repo = `${owner}/${name}`.toLowerCase();
    if (pull !== undefined) {
      if (pull !== "pull" || !/^[1-9]\d*$/.test(num || "") || Number(num) > 4294967295 || extra.length) return {invalid:true};
      pr = Number(num);
    }
  }
  const params = new URLSearchParams(query);
  const offset = Number(params.get("offset"));
  return {repo, pr, kind:pr || params.get("kind") !== "all" ? "pr" : "all",
    offset:Number.isInteger(offset) && offset >= 0 && offset <= 4294967295 ? offset : 0};
}
function outcomeHref({repo="",pr=null,kind="pr",offset=0} = {}) {
  let path = "#/outcomes" + (repo ? "/" + repo.split("/").map(encodeURIComponent).join("/") : "");
  if (pr) path += "/pull/" + pr;
  const q = new URLSearchParams();
  if (kind === "all") q.set("kind","all");
  if (offset) q.set("offset",offset);
  return path + (q.size ? "?" + q : "");
}
export function mountOutcomes(root,{api,esc,icon,stamp,inspect}) {
  const route = readOutcomeRoute(location.hash) || {repo:"",kind:"pr",pr:null,offset:0};
  if (route.invalid) {
    root.innerHTML = '<p class="empty">Invalid outcome address. <a href="#/outcomes">Browse repositories</a></p>';
    return () => {};
  }
  let snapshot = "", loading = false;
  const href = opts => esc(outcomeHref({...route,...opts}));
  const choose = repo => ({repo,pr:null,offset:0,kind:repo === "~" ? "all" : route.kind});
  function paint(value) {
    const {items,repositories,total,page_size:limit} = value;
    const scope = route.repo === "~" ? "Unassigned" : route.repo || "All repositories";
    const countField = route.kind === "pr" ? "pull_requests" : "outcomes";
    const groups = [{id:"",name:"All repositories",count:repositories.reduce((n,r)=>n+r[countField],0)},
      ...repositories.map(r=>({id:r.repository || "~",name:r.repository || "Unassigned",count:r[countField]}))];
    const rail = groups.map(g => `<a class="repo-option" href="${href(choose(g.id))}" ${g.id === route.repo ? 'aria-current="true"' : ""}>
      ${icon(g.id ? "repo" : "layers")}<span>${esc(g.name)}</span><small>${g.count}</small></a>`).join("");
    const choices = groups.slice();
    if (!choices.some(g=>g.id === route.repo)) choices.push({id:route.repo,name:scope});
    const options = choices.map(g=>`<option value="${esc(g.id)}" ${g.id === route.repo ? "selected" : ""}>${esc(g.name)}</option>`).join("");
    const rows = items.map(v=>{
      if (v.build) return `<article class="outcome-row"><div class="outcome-description">
        <h3>${esc(v.label || v.build.repository)}</h3><details><summary>Build evidence</summary>${buildEvidence(v.build,esc)}</details></div></article>`;
      const ref = v.pr ? `<a class="pr-ref" href="${href({repo:v.repository,pr:v.pr,kind:"pr",offset:0})}">${esc(v.repository)}#${v.pr}</a>` :
        v.repository ? `<a class="pr-ref" href="${href({...choose(v.repository),kind:"all"})}">${esc(v.repository)}</a>` : '<small>Unassigned</small>';
      const open = v.url && /^https:\/\//i.test(v.url) ? `<a href="${esc(v.url)}" target="_blank" rel="noopener noreferrer">${v.pr ? "Open PR" : "Open link"} ${icon("external")}</a>` : "";
      return `<article class="outcome-row"><span class="outcome-icon">${icon(v.pr ? "branch" : "doc")}</span>
        <div class="outcome-description">${ref}<h3>${esc(v.label)}</h3><p class="metadata"><span>${esc(v.workflow)}</span> <span>${esc(v.step)}</span> <span>Attempt ${v.attempt}</span></p><small>${esc(stamp(v.produced_at))}</small></div>
        <div class="outcome-actions">${open}<button type="button" class="subtle" data-origin="${esc(v.run_id)}" data-ordinal="${v.ordinal}">View evidence</button></div></article>`;
    }).join("");
    root.innerHTML = `<div class="results-workbench"><aside class="repo-rail"><h2>Repositories</h2><div class="repo-options">${rail}</div>
      <div class="repo-select"><label for="repo-choice">Repository</label><select id="repo-choice">${options}</select></div></aside>
      <section class="results-list"><div class="results-top"><h2>${esc(scope)}${route.pr ? "#"+route.pr : ""}</h2><button type="button" class="subtle" data-copy>Copy view link</button></div>
      <div class="results-controls"><div class="segments"><a href="${href({pr:null,kind:"pr",offset:0})}" ${route.kind === "pr" ? 'aria-current="true"' : ""}>Pull requests</a>
      <a href="${href({pr:null,kind:"all",offset:0})}" ${route.kind === "all" ? 'aria-current="true"' : ""}>All outcomes</a></div><small>${total} ${total===1?"result":"results"}</small></div>
      ${rows || `<div class="outcome-empty">${icon(route.kind === "pr" ? "branch" : "doc")}<h3>${route.offset ? "No more results" : route.kind === "pr" ? "No recorded pull requests" : "No recorded outcomes"}</h3>
      <p>${route.kind === "pr" ? "PR links returned by workflow steps appear here." : "Agent artifacts appear here when a step finishes."}</p></div>`}
      <div class="outcome-pages">${route.offset ? `<a href="${href({offset:Math.max(0,route.offset-limit)})}">Previous</a>` : ""}
      ${route.offset+limit < total ? `<a href="${href({offset:route.offset+limit})}">Next</a>` : ""}</div><div class="copy-status hint" role="status"></div></section></div>`;
    root.querySelector("#repo-choice").onchange = e=>{location.hash=outcomeHref(choose(e.target.value));};
    root.querySelector("[data-copy]").onclick = async () => {
      const address = location.href.split("#")[0] + outcomeHref(route);
      const box = root.querySelector(".copy-status");
      try {await navigator.clipboard.writeText(address); box.textContent="View link copied.";}
      catch {box.innerHTML=`<label>View link<input readonly value="${esc(address)}"></label>`;box.querySelector("input").select();}
    };
  }
  root.onclick = e=>{const b=e.target.closest("[data-origin]");if(b)inspect(b.dataset.origin,Number(b.dataset.ordinal),b);};
  async function refresh() {
    if (loading || !root.isConnected) return;
    loading = true;
    const q = new URLSearchParams({kind:route.kind,offset:route.offset});
    if (route.repo) q.set("repo",route.repo);
    if (route.pr) q.set("pr",route.pr);
    try {
      const value = await api("outcomes?"+q);
      if (!root.isConnected) return;
      const key=JSON.stringify(value);
      if (key!==snapshot) {paint(value);snapshot=key;}
    } catch(e) {
      if (root.isConnected) {
        snapshot="";root.innerHTML=`<p role="alert">${esc(e.message)} <button class="subtle" data-retry>Retry</button></p>`;
        root.querySelector("[data-retry]").onclick=refresh;
      }
    } finally { loading=false; }
  }
  refresh();
  return refresh;
}
