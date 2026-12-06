const TYPES = {
  agent: {label: "Agent", icon: "agent", fields: {name: "Agent step", adapter: "demo", instruction: "Prepare the requested outcome with supporting evidence.", ceiling_cents: 0}},
  evaluate: {label: "Evaluation", icon: "eval", fields: {name: "Check evidence", min_chars: 80, terms: []}},
  approval: {label: "Approval", icon: "review", fields: {name: "Owner approval", nudge_after_seconds: 300}},
};

function readDefinition(raw) {
  const w = JSON.parse(raw);
  if (!w || !Array.isArray(w.steps) || !w.steps.length || w.steps.length > 32) {
    throw Error("Use between 1 and 32 steps.");
  }
  for (const s of w.steps) {
    if (!s || !Object.hasOwn(TYPES, s.kind) || typeof s.name !== "string" ||
        (s.kind === "evaluate" && (!Array.isArray(s.terms) || !s.terms.every(t => typeof t === "string")))) {
      throw Error("Each step needs a name and a supported configuration.");
    }
  }
  return w;
}

export function mountDesigner(root, initial, adapters, {esc, icon, revisions}) {
  let workflow = structuredClone(initial);
  let selected = workflow.steps[0];
  let rework = workflow.steps[workflow.rework_from];
  let mode = "canvas", raw = "", expanded = false, dragging = null, touch = null;
  const find = s => root.querySelector(s);
  const error = text => { document.querySelector("#modal-error").textContent = text; };
  const definition = () => ({...workflow, rework_from: workflow.steps.indexOf(rework)});
  const field = (label, key, value, {scope = "step", type = "text", limit} = {}) => {
    const attrs = `data-field="${key}" data-scope="${scope}" ${limit ? `maxlength="${limit}"` : ""}`;
    const element = type === "area" ? `<textarea ${attrs}>${esc(value)}</textarea>`
      : `<input ${attrs} type="${type}" ${type === "number" ? 'min="0" step="1"' : ""} value="${esc(value)}">`;
    return `<label>${label}${element}</label>`;
  };
  function inspector() {
    if (!selected) return '<p class="hint">Add a step to configure it.</p>';
    const s = selected, kind = TYPES[s.kind];
    const name = field("Step name", "name", s.name, {limit: 100});
    let settings;
    if (s.kind === "agent") {
      const names = {hermes:"Hermes", pi:"Pi", opencode:"OpenCode", demo:"Demo"};
      const runtimes = new Set(["hermes","pi","opencode",...Object.keys(adapters),s.adapter]);
      const runtimeOptions = [...runtimes].map(id=>`<option value="${esc(id)}" ${id===s.adapter ? "selected" : ""}>${esc(Object.hasOwn(names,id) ? names[id] : id)}${Object.hasOwn(adapters,id) ? "" : " (setup required)"}</option>`).join("");
      const setup = !Object.hasOwn(adapters,s.adapter);
      const latest = new Map();
      for(const r of revisions) {
        if(!latest.has(r.resource_id) || latest.get(r.resource_id).version<r.version)latest.set(r.resource_id,r);
      }
      const selectedSkills = s.skills || [];
      const available = revisions.filter(r=>(latest.get(r.resource_id)===r && !r.archived) || s.prompt===r.revision || selectedSkills.includes(r.revision));
      const caption = r=>`${esc(r.name)} (v${r.version})`;
      const prompts = available.filter(r=>r.kind==="prompt").map(r=>`<option value="${esc(r.revision)}" ${r.revision===s.prompt ? "selected" : ""}>${caption(r)}</option>`).join("");
      const skills = available.filter(r=>r.kind==="skill").map(r=>`<label><input type="checkbox" data-skill="${esc(r.revision)}" ${selectedSkills.includes(r.revision) ? "checked" : ""}>${caption(r)}</label>`).join("");
      settings = `<div class="form-section form-fields form-fields--single">
        ${name}${field("Instruction", "instruction", s.instruction, {type: "area", limit: 8000})}
      </div>
      <section class="form-section" aria-labelledby="step-execution-title">
        <h4 id="step-execution-title">Runtime and budget</h4>
        <div class="form-fields form-fields--single">
          <label><span id="step-runtime-label">Agent runtime</span>
            <select id="step-runtime" data-runtime aria-labelledby="step-runtime-label" aria-describedby="step-runtime-help">${runtimeOptions}</select>
            <small id="step-runtime-help">${setup ? "Configure this runtime on the hub and worker before launch." : `Registered charge: ${adapters[s.adapter]}¢ per step.`}</small>
          </label>
          ${s.adapter === "browser" ? field("Watched paths (one per line, directory names end in /)", "when_changed", (s.when_changed || []).join("\n"), {type:"area"}) : ""}
          ${field("Step ceiling (cents)", "ceiling_cents", s.ceiling_cents, {type: "number"})}
        </div>
      </section>
      <details class="form-section form-disclosure" ${s.prompt || selectedSkills.length ? "open" : ""}>
        <summary>Prompts and skills</summary>
        <div class="form-fields form-fields--single">
          <label>Managed prompt<select id="step-prompt" data-prompt><option value="">None</option>${prompts}</select></label>
        </div>
        <fieldset class="skill-options"><legend>Skills</legend>${skills || '<small>Create a skill in Agent Hub.</small>'}</fieldset>
      </details>`;
    } else if (s.kind === "evaluate") {
      settings = `<div class="form-section form-fields form-fields--single">
        ${name}${field("Minimum characters", "min_chars", s.min_chars, {type: "number"})}
        ${field("Required terms (one per line)", "terms", s.terms.join("\n"), {type: "area"})}
      </div>`;
    } else {
      settings = `<div class="form-section form-fields form-fields--single">
        ${name}${field("Remind after (seconds)", "nudge_after_seconds", s.nudge_after_seconds, {type: "number"})}
      </div>`;
    }
    return `<h3>${icon(kind.icon)} ${kind.label} settings</h3><div>${settings}</div><div class="form-footer">
      <button type="button" class="subtle remove-step" data-remove>Remove step</button>
    </div>`;
  }
  function row(step, i) {
    const kind = TYPES[step.kind];
    return `<li class="design-step" data-position="${i}" data-active="${step === selected}">
      <button type="button" class="grip" draggable="true" data-move="${i}" aria-label="Drag step ${i+1}">${icon("grip")}</button>
      <button type="button" class="step-select" data-select="${i}" aria-pressed="${step === selected}">${icon(kind.icon)}
      <span><small class="metadata"><span>Step ${i+1}</span> <span>${kind.label}</span> ${step === rework ? "<span>Rework target</span>" : ""}</small><strong>${esc(step.name || "Untitled step")}</strong></span></button>
      <button type="button" data-shift="-1" data-index="${i}" aria-label="Move step ${i+1} up" ${i === 0 ? "disabled" : ""}>${icon("up")}</button>
      <button type="button" data-shift="1" data-index="${i}" aria-label="Move step ${i+1} down" ${i+1 === workflow.steps.length ? "disabled" : ""}>${icon("down")}</button></li>`;
  }
  const targets = () => `<option value="-1">Choose an agent</option>` + workflow.steps.map((s,i) => s.kind === "agent"
    ? `<option value="${i}" ${s === rework ? "selected" : ""}>${i+1}. ${esc(s.name)}</option>` : "").join("");
  function paint(message = "") {
    root.innerHTML = `<form id="import" novalidate>
      <div class="design-bar"><div class="segments"><button type="button" data-mode="canvas" aria-pressed="${mode === "canvas"}">${icon("layers")} Canvas</button>
      <button type="button" data-mode="json" aria-pressed="${mode === "json"}">JSON</button></div><small>${workflow.steps.length} / 32 steps</small></div>
      ${mode === "json" ? `<div class="form-section form-fields form-fields--single"><label>Workflow definition<textarea class="code" name="definition" spellcheck="false">${esc(raw)}</textarea></label></div>` : `
      <div class="design-layout"><section class="design-canvas" aria-label="Workflow canvas">
      <div class="form-section form-fields form-fields--single">${field("Workflow name", "name", workflow.name, {scope: "workflow", limit: 120})}</div>
      <div class="design-bar"><h3>Execution order</h3><small>Drag to arrange</small></div><ol class="step-lane">${workflow.steps.map(row).join("")}</ol>
      <div class="step-palette"><small>Add step</small>${Object.entries(TYPES).map(([id,k]) =>
        `<button type="button" draggable="true" data-kind="${id}" aria-label="Add ${k.label.toLowerCase()} step">${icon(k.icon)} ${k.label}</button>`).join("")}</div>
      <details class="form-section form-disclosure workflow-config" ${expanded ? "open" : ""}><summary>Workflow settings</summary>
      <div class="form-fields form-fields--single">${field("Description", "description", workflow.description, {scope: "workflow", type: "area", limit: 2000})}</div>
      <div class="form-fields">${field("Run budget (cents)", "budget_cents", workflow.budget_cents, {scope: "workflow", type: "number"})}
      ${field("Attempt limit", "max_attempts", workflow.max_attempts, {scope: "workflow", type: "number"})}
      <label><span id="workflow-memory-label">Workflow memory</span><select id="workflow-memory" data-memory aria-labelledby="workflow-memory-label"><option value="off" ${!workflow.memory?"selected":""}>Off</option><option value="on" ${workflow.memory?"selected":""}>Learn from completed runs</option></select></label>
      <label><span id="rework-label">Rework target</span><select data-loop id="rework" aria-labelledby="rework-label">${targets()}</select></label></div></details></section>
      <section class="design-inspector" aria-label="Selected step settings">${inspector()}</section></div>`}
      <div class="form-footer form-footer--sticky design-foot"><small class="form-status" role="status">${esc(message || "Saves a new template.")}</small><button class="primary">Save template</button></div></form>`;
    const config = find(".workflow-config");
    if (config) config.ontoggle = () => {expanded = config.open;};
  }
  function refocus() {
    find(`[data-select="${workflow.steps.indexOf(selected)}"]`)?.focus({preventScroll:true});
  }
  function place(item, gap) {
    if (!item || gap == null) return;
    const steps = workflow.steps;
    if ("kind" in item) {
      if (steps.length >= 32) {error("Use up to 32 steps."); return;}
      selected = {kind: item.kind, ...structuredClone(TYPES[item.kind].fields)};
      steps.splice(gap, 0, selected);
      if (!rework && selected.kind === "agent") rework = selected;
    } else {
      const i = item.index;
      if (gap === i || gap === i + 1) return;
      [selected] = steps.splice(i, 1);
      steps.splice(gap > i ? gap - 1 : gap, 0, selected);
    }
    error(""); paint(`Selected step ${steps.indexOf(selected)+1} of ${steps.length}.`); refocus();
  }
  function payload(el) {
    if (!el) return null;
    return el.hasAttribute("data-kind") ? {kind: el.dataset.kind} : {index: Number(el.dataset.move)};
  }
  function gapAt(el, y) {
    const lane = el?.closest(".step-lane");
    if (!lane || !root.contains(lane)) return null;
    for (const li of lane.children) {
      const rect = li.getBoundingClientRect();
      if (y < rect.top + rect.height/2) return Number(li.dataset.position);
    }
    return workflow.steps.length;
  }
  function mark(gap) {
    root.querySelectorAll("[data-drop]").forEach(el => el.removeAttribute("data-drop"));
    if (gap == null) return;
    const atEnd = gap === workflow.steps.length;
    const el = find(atEnd ? ".step-lane li:last-child" : `[data-position="${gap}"]`);
    if (el) el.dataset.drop = atEnd ? "after" : "before";
  }
  root.oninput = e => {
    const el = e.target, key = el.dataset.field;
    if (el.name === "definition") {raw = el.value; return;}
    if (!key) return;
    const object = el.dataset.scope === "workflow" ? workflow : selected;
    object[key] = el.type === "number" ? (el.value === "" ? null : Number(el.value)) :
      ["terms","when_changed"].includes(key) ? el.value.split(/\r?\n/).map(t => t.trim()).filter(Boolean) : el.value;
    if (key === "name" && object === selected) {
      find(`[data-select="${workflow.steps.indexOf(selected)}"] strong`).textContent = selected.name || "Untitled step";
      find("[data-loop]").innerHTML = targets();
    }
    error("");
  };
  root.onchange = e => {
    const el=e.target;
    if (el.hasAttribute("data-memory")) {
      workflow.memory = el.value === "on";
    } else if (el.hasAttribute("data-runtime")) {
      selected.adapter=el.value;
      if (selected.adapter !== "browser") delete selected.when_changed;
      paint(); find("[data-runtime]").focus();
    } else if (el.hasAttribute("data-prompt")) {
      if(el.value) selected.prompt=el.value; else delete selected.prompt;
    } else if (el.dataset.skill) {
      const skills=selected.skills || [];
      if (el.checked && skills.length>=8) {el.checked=false; error("Choose up to eight skills.");return;}
      selected.skills=el.checked ? [...skills,el.dataset.skill] : skills.filter(id=>id!==el.dataset.skill);
    } else if (e.target.hasAttribute("data-loop")) {
      rework = workflow.steps[Number(e.target.value)];
      paint(); find("[data-loop]").focus();
    }
  };
  root.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.mode && b.dataset.mode !== mode) {
      if (mode === "json") {
        try { workflow = readDefinition(raw); } catch(ex) {error(ex.message); return;}
        selected = workflow.steps[0]; rework = workflow.steps[workflow.rework_from];
      } else raw = JSON.stringify(definition(), null, 2);
      mode = b.dataset.mode; error(""); paint(); find(`[data-mode="${mode}"]`).focus();
    } else if (b.hasAttribute("data-select")) {
      selected = workflow.steps[Number(b.dataset.select)]; paint(); refocus();
    } else if (b.dataset.kind) place({kind:b.dataset.kind}, workflow.steps.length);
    else if (b.dataset.shift) {
      const index = Number(b.dataset.index);
      place({index}, index + (b.dataset.shift === "1" ? 2 : -1));
    } else if (b.hasAttribute("data-remove")) {
      const i = workflow.steps.indexOf(selected);
      workflow.steps.splice(i, 1);
      if (selected === rework) rework = workflow.steps.find(s => s.kind === "agent");
      selected = workflow.steps[Math.min(i,workflow.steps.length-1)];
      paint("Step removed."); refocus();
    }
  };
  root.ondragstart = e => {
    dragging = payload(e.target.closest("[draggable=true]"));
    if (!dragging) return;
    e.dataTransfer.effectAllowed = dragging.kind ? "copy" : "move";
    e.dataTransfer.setData("text/plain", "Flywheel step");
  };
  root.ondragover = e => {
    const gap = gapAt(e.target,e.clientY);
    if (dragging && gap != null) {e.preventDefault(); mark(gap);}
  };
  root.ondrop = e => {
    if (!dragging) return;
    e.preventDefault(); const item = dragging; dragging = null;
    mark(null); place(item,gapAt(e.target,e.clientY));
  };
  root.ondragend = () => {dragging = null; mark(null);};
  root.onpointerdown = e => {
    const item = payload(e.target.closest("[draggable=true]"));
    if (item && e.pointerType !== "mouse") touch = {id:e.pointerId,x:e.clientX,y:e.clientY,item,active:false};
  };
  root.onpointermove = e => {
    if (touch?.id !== e.pointerId) return;
    if (!touch.active && Math.hypot(e.clientX-touch.x,e.clientY-touch.y) < 8) return;
    touch.active = true;
    root.setPointerCapture(e.pointerId);
    mark(gapAt(document.elementFromPoint(e.clientX,e.clientY),e.clientY));
    const dialog = root.closest("dialog"), rect = dialog.getBoundingClientRect();
    if (e.clientY < rect.top+40) dialog.scrollTop -= 16;
    if (e.clientY > rect.bottom-40) dialog.scrollTop += 16;
  };
  root.onpointerup = e => {
    if (touch?.id !== e.pointerId) return;
    const gesture = touch; touch = null; mark(null);
    if (gesture.active) {
      place(gesture.item,gapAt(document.elementFromPoint(e.clientX,e.clientY),e.clientY));
      const stop = ev => {ev.preventDefault(); ev.stopImmediatePropagation();};
      root.addEventListener("click",stop,{capture:true,once:true});
      setTimeout(() => root.removeEventListener("click",stop,true),0);
    }
  };
  root.onpointercancel = () => {touch = null; mark(null);};
  paint();
  return () => {
    const w = mode === "json" ? readDefinition(raw) : definition();
    if (!w.name?.trim()) throw Error("Give the workflow a name.");
    if (w.steps[w.rework_from]?.kind !== "agent") throw Error("Choose an agent as the rework target.");
    if (w.steps.some((s,i) => s.kind !== "agent" && i <= w.rework_from)) throw Error("Place checks and approvals after the rework agent.");
    return w;
  };
}
