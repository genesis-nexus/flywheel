export function mountHub(root, {api, esc, icon, modal, editable, admin, extensionCatalog}) {
  let revisions = [], kind = "prompt", showArchived = false, pending = 0;
  const label = () => kind === "prompt" ? "prompt" : "skill";
  function groups() {
    const result = new Map();
    for (const row of revisions) {
      if (row.kind !== kind) continue;
      if (!result.has(row.resource_id)) result.set(row.resource_id,[]);
      result.get(row.resource_id).push(row);
    }
    return [...result.values()].map(rows=>rows.sort((a,b)=>b.version-a.version))
      .sort((a,b)=>a[0].name.localeCompare(b[0].name));
  }
  function paint() {
    const cards = groups().filter(rows=>showArchived === rows[0].archived).map(rows=>{
      const current=rows[0];
      return `<article class="hub-card"><div class="hub-card-head">${icon(kind === "prompt" ? "doc" : "layers")}
        <h3>${esc(current.name)}</h3><small>v${current.version}</small></div>
        <p>${esc(current.body)}</p><div class="hub-card-foot"><span>Edited by ${esc(current.author)}</span>
        ${editable ? `<button class="subtle" data-edit="${esc(current.revision)}">${current.archived ? "Restore" : "Edit"}</button>` : ""}</div>
        <details><summary>Revision history (${rows.length})</summary>${rows.map(r=>`<section><strong>${esc(r.name)} (v${r.version})</strong><small class="metadata"><span>${esc(r.author)}</span> ${r.archived ? "<span>Archived</span>" : ""}</small><p>${esc(r.body)}</p></section>`).join("")}</details></article>`;
    }).join("");
    root.innerHTML=`<div class="hub-toolbar"><div class="segments"><button data-kind="prompt" aria-pressed="${kind==="prompt"}">Prompts</button><button data-kind="skill" aria-pressed="${kind==="skill"}">Skills</button>${document.querySelector('meta[name="flywheel-extensions"]') ? `<button data-kind="extensions" aria-pressed="${kind==="extensions"}">GitHub extensions</button>` : ""}</div>
      <div class="hub-actions"><button class="subtle" data-archived aria-pressed="${showArchived}">${showArchived ? "Show active" : "Show archived"}</button><button class="subtle" data-refresh>Refresh</button>
      ${editable ? `<button class="primary" data-new>${icon("plus")}New ${label()}</button>` : ""}</div></div>
      <div class="hub-grid">${cards || `<p class="muted">No ${showArchived ? "archived " : ""}${label()}s.</p>`}</div>`;
    if(kind==="extensions") {
      root.querySelector(".hub-actions").remove();
      const body=root.querySelector(".hub-grid");
      body.className="extension-catalog";
      extensionCatalog(body,{api,esc,editable,admin});
    }
  }
  async function reload() {
    const request=++pending;
    try {
      const data=await api("resources");
      if (!root.isConnected || request!==pending) return;
      revisions=data; paint();
    } catch(e) {
      if(root.isConnected && request===pending) root.innerHTML=`<p role="alert">${esc(e.message)} <button data-refresh class="subtle">Retry</button></p>`;
    }
  }
  function editor(current) {
    const archived=Boolean(current?.archived);
    modal(current ? `Edit ${label()}` : `New ${label()}`, `<form id="resource-editor">
      <section class="form-section" aria-labelledby="resource-details-title">
        <h3 id="resource-details-title">${kind==="prompt" ? "Prompt details" : "Skill details"}</h3>
        <div class="form-fields form-fields--single">
          <label>Name<input name="name" maxlength="120" required value="${esc(current?.name || "")}"></label>
          <label>${kind==="prompt" ? "Prompt text" : "Skill instructions"}<textarea name="body" rows="8" maxlength="4000" required>${esc(current?.body || "")}</textarea></label>
        </div>
        <p class="form-description">${current ? `Saving creates version ${current.version+1}. Workflows using earlier versions keep them.` : "Available to workflow authors in both consoles."}</p>
      </section>
      <div class="form-footer">${current && !archived ? '<button value="archive" class="secondary">Archive</button>' : ""}<button class="primary" value="save">${archived ? "Restore resource" : "Save revision"}</button></div></form>`);
    const form=document.querySelector("#resource-editor");
    form.onsubmit=async e=>{
      e.preventDefault();e.stopPropagation();
      if(form.getAttribute("aria-busy")==="true")return;
      const archive=e.submitter?.value==="archive";
      const values=Object.fromEntries(new FormData(form));
      form.setAttribute("aria-busy","true");
      try {
        await api("resources",{parent:current?.revision || null,kind,...values,archived:archive});
        if(form.isConnected) document.querySelector("#modal").close();
        showArchived=archive;
        if(root.isConnected)await reload();
      } catch(err) {
        if(form.isConnected)document.querySelector("#modal-error").textContent=err.message;
      } finally {form.removeAttribute("aria-busy");}
    };
    form.elements.name.focus();
  }
  root.onclick=e=>{
    const b=e.target.closest("button");if(!b)return;
    if(b.dataset.kind){kind=b.dataset.kind;showArchived=false;paint();}
    else if(b.hasAttribute("data-refresh"))reload();
    else if(b.hasAttribute("data-archived")){showArchived=!showArchived;paint();}
    else if(editable && b.hasAttribute("data-new"))editor(null);
    else if(editable && b.dataset.edit)editor(revisions.find(r=>r.revision===b.dataset.edit));
  };
  reload();
}
