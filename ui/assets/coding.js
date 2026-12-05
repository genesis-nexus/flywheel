// Coding controls are available when the launcher serves both consoles.
export const codingAvailable = () => Boolean(document.querySelector('meta[name="flywheel-launcher"]'));

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

function showChecks(list, checks) {
  list.replaceChildren(...checks.map(check=>{
    const row = node("li", undefined, "worker-check");
    const status = node("strong", check.ready ? "Ready" : check.on_save ? "On save" : "Check needed");
    status.dataset.state = check.ready ? "ready" : check.on_save ? "on-save" : "needs-check";
    const description = node("div");
    description.append(node("strong", check.label), node("small", check.detail));
    row.append(description,status);
    return row;
  }));
}

export function mountSetup(root, api) {
  const details = node("details", undefined, "form-disclosure");
  details.append(node("summary", "Check coding setup"));
  const list = node("ul", undefined, "grades");
  details.append(list);
  root.append(details);
  details.ontoggle = async () => {
    if (!details.open) return;
    list.replaceChildren(node("li", "Checking this installation…"));
    try {
      const {checks} = await api("coding/setup");
      list.replaceChildren(...checks.map(c => node("li", (c.ready ? "Ready · " : c.optional ? "Optional · " : "Setup needed · ") + c.label + " — " + c.detail)));
    } catch (e) { list.replaceChildren(node("li", e.message)); }
  };
}

export async function mountWorkerConfig(root, api, chooseFolder) {
  const attached = () => root.isConnected && root.closest("dialog")?.open;
  let profile;
  try {
    profile = await api("coding/profile");
  } catch (error) {
    if (attached()) root.replaceChildren(node("p", error.message, "form-error"));
    return;
  }
  if (!attached()) return;
  if (!profile.editable) {
    root.replaceChildren(node("p", profile.local_required
      ? "Open the Local developer console to edit the Hermes worker."
      : "Worker settings are managed by the launcher in this workspace."));
    const checks = node("div", undefined, "coding-setup");
    root.append(checks);
    mountSetup(checks, api);
    return;
  }
  root.innerHTML = `<form id="worker-config">
    <div id="worker-state" class="worker-state" role="status"></div>
    <section class="form-section worker-main-section" aria-labelledby="worker-repository-title">
      <h3 id="worker-repository-title"><label for="worker-checkout">Project folder</label></h3>
      <div class="folder-field-controls">
        <input id="worker-checkout" name="checkout" placeholder="Choose a Git checkout or paste its path" required>
        <button type="button" id="browse-checkout" class="secondary" aria-haspopup="dialog">Browse folders</button>
      </div>
      <p id="worker-repository-summary" class="form-description" role="status"></p>
      <details id="worker-git" class="form-disclosure" hidden>
        <summary>Repository and commit</summary>
        <div class="form-fields">
          <label>Repository name<input name="repository" placeholder="owner/repository" spellcheck="false"></label>
          <label>Pinned commit<input name="revision" pattern="[a-f0-9]{40}" maxlength="40" placeholder="Use current commit" spellcheck="false"></label>
        </div>
        <button type="button" id="worker-head" class="text-button">Use current commit</button>
      </details>
      <p id="worker-revision-error" class="form-error" role="alert"></p>
    </section>
    <section class="form-section worker-main-section" aria-labelledby="worker-model-title">
      <h3 id="worker-model-title"><label for="worker-model-source">Model connection</label></h3>
      <select id="worker-model-source" name="model_source" required>
        <option value="">Choose a connection</option>
        <option value="copilot-cli">GitHub Copilot CLI</option>
        <option value="chatgpt">ChatGPT / Codex</option>
        <option value="copilot">GitHub Copilot (VS Code)</option>
        <option value="endpoint">Custom model endpoint</option>
      </select>
      <p id="worker-model-status" class="form-description" role="status" hidden></p>
      <div id="worker-subscription-help">
        <p class="form-description" id="worker-connection-help"></p>
        <button type="button" class="text-button" id="worker-refresh-model">Refresh connections</button>
      </div>
      <fieldset id="worker-endpoint" class="worker-fieldset" aria-label="Custom model endpoint" hidden disabled>
      <p class="form-description">Use an OpenAI-compatible URL reachable from the worker’s container network.</p>
      <div class="form-fields">
        <label>Endpoint URL<input type="url" name="base_url" placeholder="http://model:8000/v1" required></label>
        <label>Model ID<input name="model" placeholder="Model name from your endpoint" required></label>
      </div>
      <label class="worker-key-option"><input type="checkbox" name="use_key">Endpoint requires an API key</label>
      <div class="form-fields form-fields--single" id="worker-key-field" hidden>
        <label><span id="worker-key-label">Model API key</span><input type="password" name="api_key" autocomplete="new-password" aria-labelledby="worker-key-label" aria-describedby="worker-key-help">
          <small id="worker-key-help"></small></label>
      </div>
      </fieldset>
    </section>
    <details class="form-section form-disclosure" id="worker-advanced">
        <summary>Advanced settings <small id="worker-verification-summary"></small></summary>
        <div class="form-fields">
          <label>Container engine<select name="container_engine"><option value="docker">Docker</option><option value="podman">Podman</option></select></label>
          <label id="worker-network">Model network<input name="network" placeholder="flywheel-model"></label>
          <label>Verification mode<select name="verification"><option value="patch">Built-in patch check</option><option value="custom">Project tests</option></select></label>
        </div>
        <fieldset class="form-fields worker-fieldset" id="worker-custom-verifier" hidden disabled>
          <legend>Project test container</legend>
          <label><span id="worker-test-image-label">Test container image</span><input name="verifier_image" placeholder="Image name or digest" aria-labelledby="worker-test-image-label" aria-describedby="worker-test-image-help" required>
            <small id="worker-test-image-help">Image with the tools and dependencies your project’s tests need.</small></label>
          <label><span id="worker-check-label">Test command</span><input name="check" placeholder="/opt/checks/acceptance" aria-labelledby="worker-check-label" aria-describedby="worker-check-help" required>
            <small id="worker-check-help">Executable path under /opt in the test image.</small></label>
        </fieldset>
    </details>
    <section id="worker-activity" class="form-section" aria-labelledby="worker-activity-title" hidden>
      <div class="worker-activity-heading">
        <h3 id="worker-activity-title" aria-live="polite"></h3><span id="worker-elapsed" aria-label="Elapsed time"></span>
      </div>
      <div role="log" aria-label="Configuration activity"><ol id="worker-activity-list"></ol></div>
      <details id="worker-check-results" class="form-disclosure" hidden>
        <summary>Check results</summary><ul id="worker-check-list"></ul>
      </details>
      <button type="button" class="text-button" data-action="github-publisher" hidden>Set up draft PR publishing</button>
    </section>
    <div class="form-footer form-footer--sticky">
      <button type="submit" class="primary" value="save">Save worker</button>
      <button type="submit" class="text-button" value="check">Check worker</button>
    </div>
  </form>`;
  const form = root.querySelector("form");
  const fields = form.elements;
  const revisionError = form.querySelector("#worker-revision-error");
  const activity = form.querySelector("#worker-activity");
  const activityTitle = form.querySelector("#worker-activity-title");
  const activityList = form.querySelector("#worker-activity-list");
  const elapsed = form.querySelector("#worker-elapsed");
  const results = form.querySelector("#worker-check-results");
  const status = form.querySelector("#worker-state");
  const summary = form.querySelector("#worker-repository-summary");
  const gitDetails = form.querySelector("#worker-git");
  const verifier = form.querySelector("#worker-custom-verifier");
  const headButton = form.querySelector("#worker-head");
  const endpoint = form.querySelector("#worker-endpoint");
  const modelStatus = form.querySelector("#worker-model-status");
  const subscriptionHelp = form.querySelector("#worker-subscription-help");
  const refreshModel = form.querySelector("#worker-refresh-model");
  let headRequest = 0;
  let useCurrentCommit = false;
  function showStatus() {
    status.dataset.state = profile.startup_error ? "setup" : profile.pending ? "pending" : profile.active ? "active" : "setup";
    status.hidden = !(profile.startup_error || profile.pending || profile.active);
    status.textContent = profile.startup_error ? "Worker could not start. " + profile.startup_error
      : profile.pending ? "Profile saved. Restart Flywheel after active runs finish to apply it."
      : profile.active ? "This profile is active."
        : "";
    form.querySelector("#worker-key-help").textContent = profile.has_key
      ? "Leave blank to keep the saved key for the same endpoint and network."
      : "The launcher stores this key for the Hermes worker.";
  }
  function showKeyField() {
    const enabled = fields.use_key.checked;
    form.querySelector("#worker-key-field").hidden = !enabled;
    fields.api_key.disabled = !enabled;
    fields.api_key.required = enabled && !profile.has_key;
    if (!enabled) fields.api_key.value = "";
  }
  function showModel() {
    const source = fields.model_source.value;
    const custom = source==="endpoint";
    const connected = profile.connections.find(connection=>connection.provider===source)?.model;
    endpoint.hidden = endpoint.disabled = !custom;
    form.querySelector("#worker-network").hidden = fields.network.disabled = !custom;
    subscriptionHelp.hidden = custom || Boolean(connected);
    modelStatus.hidden = !connected || custom;
    modelStatus.dataset.connected = String(Boolean(connected));
    modelStatus.textContent = connected ? "Connected · " + connected : "";
    form.querySelector("#worker-connection-help").textContent = source === "copilot-cli"
      ? "Run copilot login, then restart Flywheel with ./run.sh --copilot-cli."
      : source ? "In VS Code, run Flywheel: Connect a model subscription, then refresh here."
      : "Use a connected subscription or choose a custom endpoint.";
    for (const connection of profile.connections) {
      const option = fields.model_source.querySelector(`option[value="${connection.provider}"]`);
      if (!option) continue;
      option.dataset.label ??= option.textContent;
      option.textContent = option.dataset.label + (connection.model && !option.selected ? " · connected" : "");
    }
  }
  function chooseModelSource() {
    const connected = profile.connections.filter(connection=>connection.model);
    fields.model_source.value = profile.model_source || (connected.length===1 ? connected[0].provider : "");
    showModel();
  }
  refreshModel.onclick = async ()=>{
    refreshModel.disabled = true;
    try {
      const {connections} = await api("coding/profile");
      if (!attached()) return;
      profile.connections = connections;
      if (fields.model_source.value) showModel();
      else chooseModelSource();
    } catch (failure) {
      if (attached()) {
        modelStatus.hidden = false;
        modelStatus.dataset.connected = "false";
        modelStatus.textContent = failure.message;
      }
    } finally {
      refreshModel.disabled = false;
    }
  };
  function showVerification() {
    const custom = fields.verification.value==="custom";
    verifier.hidden = verifier.disabled = !custom;
    if (custom && !fields.check.value) fields.check.value = "/opt/checks/acceptance";
    const engine = fields.container_engine.selectedOptions[0].textContent;
    form.querySelector("#worker-verification-summary").textContent = engine + " · " + fields.verification.selectedOptions[0].textContent;
  }
  function showRepository() {
    const hasFolder = Boolean(fields.checkout.value.trim());
    gitDetails.hidden = !hasFolder;
    const repository = fields.repository.value.trim();
    const revision = fields.revision.value.trim();
    summary.textContent = hasFolder && repository
      ? repository + (revision ? " · Commit " + revision.slice(0, 8) : " · Current commit on save")
      : hasFolder && useCurrentCommit ? "Flywheel will use the current commit on save."
      : "Flywheel reads the repository name and current commit from this folder.";
  }
  for (const [key,value] of Object.entries(profile.settings)) {
    fields.namedItem(key).value = value;
  }
  let knownCheckout = fields.checkout.value;
  let inferredRepository = fields.repository.value;
  fields.use_key.checked = profile.has_key;
  showKeyField();
  chooseModelSource();
  showStatus();
  showVerification();
  showRepository();
  form.addEventListener("invalid", event=>{
    const details = event.target.closest("details");
    if (details) details.open = true;
  }, true);
  form.addEventListener("input", event=>{
    if (event.target === fields.checkout) updateCheckout();
    if (event.target === fields.use_key) showKeyField();
    if (event.target === fields.model_source) showModel();
    if (event.target === fields.verification || event.target === fields.container_engine) showVerification();
    if (event.target === fields.repository) showRepository();
    if (event.target === fields.revision || event.target === fields.checkout) {
      useCurrentCommit = false;
      revisionError.textContent = "";
      showRepository();
    }
    if (event.target === fields.repository && fields.repository.value.trim() &&
        revisionError.textContent === "Enter the repository name as owner/repository.") revisionError.textContent = "";
    if (!form.dataset.busy) activity.hidden = true;
    results.hidden = true;
  });
  form.querySelector("#browse-checkout").onclick = async event=>{
    if (form.dataset.busy==="true") return;
    const startPath = fields.checkout.value;
    const selected = await chooseFolder({title:"Choose checkout folder", startPath, opener:event.currentTarget});
    if (!selected || !attached() || selected === startPath) return;
    fields.checkout.value = selected;
    fields.checkout.dispatchEvent(new Event("input",{bubbles:true}));
    inspectCheckout();
  };
  function updateCheckout() {
    if (fields.checkout.value===knownCheckout) return;
    knownCheckout = fields.checkout.value;
    fields.revision.value = "";
    if (fields.repository.value===inferredRepository) fields.repository.value = "";
    headRequest++;
    showRepository();
  }
  async function inspectCheckout() {
    if (form.dataset.busy==="true") return;
    updateCheckout();
    const checkout = fields.checkout.value;
    if (!checkout) return;
    if (!fields.checkout.reportValidity()) return;
    const revision = fields.revision.value;
    const request = ++headRequest;
    const repository = fields.repository.value;
    revisionError.textContent = "";
    summary.hidden = false;
    summary.textContent = "Reading Git checkout…";
    try {
      const result = await api("coding/profile/revision", {checkout, revision});
      if (!attached() || request!==headRequest || form.dataset.busy==="true" || fields.checkout.value!==checkout) return;
      fields.checkout.value = knownCheckout = result.checkout || checkout;
      if (!useCurrentCommit && !fields.revision.value && !revision) fields.revision.value = result.revision;
      if (fields.repository.value===repository && !repository && result.repository) {
        fields.repository.value = inferredRepository = result.repository;
      }
      if (!fields.repository.value) {
        revisionError.textContent = "Enter the repository name as owner/repository.";
      }
      if (fields.revision.value===revision && result.pin_message) revisionError.textContent = result.pin_message;
      if (revisionError.textContent) gitDetails.open = true;
      results.hidden = true;
    } catch (failure) {
      if (request===headRequest) {
        revisionError.textContent = failure.message;
        gitDetails.open = true;
      }
    } finally {
      if (request===headRequest) showRepository();
    }
  }
  fields.checkout.onchange = ()=>inspectCheckout();
  headButton.onclick = ()=>{
    updateCheckout();
    headRequest++;
    fields.revision.value = "";
    useCurrentCommit = true;
    revisionError.textContent = "";
    if (!form.dataset.busy) activity.hidden = true;
    results.hidden = true;
    showRepository();
  };
  if (fields.checkout.value && fields.revision.value) inspectCheckout();
  form.onsubmit = async event=>{
    event.preventDefault();
    event.stopPropagation();
    if (form.dataset.busy==="true") return;
    const action = event.submitter.value;
    if (action==="save") {
      headRequest++;
      showRepository();
    }
    revisionError.textContent = "";
    const payload = {...Object.fromEntries(new FormData(form)), use_key:fields.use_key.checked};
    const initial = JSON.stringify(payload);
    const submit = event.submitter;
    const label = submit.textContent;
    const locked = [...fields].filter(field=>!field.matches(":disabled") && (action==="save" || field.type==="submit"));
    locked.forEach(field=>{ field.disabled = true; });
    form.dataset.busy = "true";
    submit.textContent = action==="check" ? "Checking…" : "Saving…";
    activity.hidden = false;
    activity.querySelector('[data-action="github-publisher"]').hidden = true;
    activity.dataset.state = "running";
    activityTitle.textContent = action==="check" ? "Checking worker" : "Saving worker";
    activityList.replaceChildren();
    const started = performance.now();
    function duration() {
      const seconds = Math.floor((performance.now() - started) / 1000);
      return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    }
    const timer = setInterval(() => { elapsed.textContent = duration(); }, 1000);
    elapsed.textContent = duration();
    function log(message) {
      const list = activityList;
      const following = list.scrollTop + list.clientHeight >= list.scrollHeight - 4;
      const entry = node("li");
      entry.append(node("span", duration()), node("span", message));
      list.append(entry);
      if (following) list.scrollTop = list.scrollHeight;
    }
    log("Contacting the launcher");
    activity.scrollIntoView({block:"nearest"});
    results.hidden = true;
    try {
      const result = await api("coding/profile"+(action==="check" ? "/check" : ""), payload, log);
      if (!attached()) return;
      if (action==="check") {
        const current = {...Object.fromEntries(new FormData(form)), use_key:fields.use_key.checked};
        if (initial !== JSON.stringify(current)) {
          activity.dataset.state = "attention";
          activityTitle.textContent = "Settings changed";
          log("Check again to see results for the edited settings.");
          return;
        }
        const blockers = result.checks.filter(check => !check.ready && !check.on_save);
        activityTitle.textContent = blockers.length ? "Worker needs attention" : "Checks passed";
        if (!blockers.length) log("You can save this worker.");
        for (const check of blockers) log(check.label + " · " + check.detail);
        activity.dataset.state = blockers.length ? "attention" : "done";
        results.hidden = false;
        showChecks(form.querySelector("#worker-check-list"), result.checks);
        const pin = result.checks.find(check=>check.label==="Pinned Git commit");
        if (pin) revisionError.textContent = pin.ready ? "" : pin.detail;
        results.open = blockers.length > 0;
        if (pin && !pin.ready) gitDetails.open = true;
        activity.scrollIntoView({block:"nearest"});
      } else {
        profile = result;
        for (const field of ["checkout","repository","revision"]) fields[field].value = profile.settings[field];
        knownCheckout = fields.checkout.value;
        inferredRepository = fields.repository.value;
        useCurrentCommit = false;
        revisionError.textContent = "";
        if (fields.api_key.value === payload.api_key) fields.api_key.value = "";
        showKeyField();
        showStatus();
        showRepository();
        activity.dataset.state = "done";
        activityTitle.textContent = "Worker saved";
        log(status.textContent);
        activity.querySelector('[data-action="github-publisher"]').hidden = false;
      }
    } catch (failure) {
      if (attached()) {
        if (failure.field==="checkout") {
          revisionError.textContent = failure.message;
          gitDetails.open = Boolean(fields.checkout.value);
        }
        activity.dataset.state = "failed";
        activityTitle.textContent = action==="check" ? "Worker check failed" : "Worker save failed";
        log(failure.message);
        activity.scrollIntoView({block:"nearest"});
      }
    } finally {
      clearInterval(timer);
      elapsed.textContent = duration();
      delete form.dataset.busy;
      locked.forEach(field=>{ field.disabled = false; });
      submit.textContent = label;
    }
  };
}

export function mountCoding(root, run, api, refresh, initialNote = "") {
  const route = "coding/" + encodeURIComponent(run.id);
  const activity = node("ol", undefined, "coding-activity");
  const evidence = node("div");
  const note = node("textarea");
  note.maxLength = 2000;
  note.value = initialNote;
  note.dataset.codingNote = run.id;
  const label = node("label", "Follow-up for the next Hermes turn");
  label.append(note);
  const send = node("button", "Send follow-up", "secondary");
  const stop = node("button", "Stop run", "danger");
  const publish = node("button", "Open draft PR", "primary");
  const actions = node("div", undefined, "actions");
  actions.append(send, stop, publish);
  const status = node("p");
  status.setAttribute("role", "status");
  root.append(node("h3", "Hermes session"), activity, evidence, label, actions, status);
  let state, busy = false, timer, closed = false, sequence = 0;
  const buttons = [send, stop, publish];
  buttons.forEach(b => { b.type = "button"; b.hidden = true; });
  label.hidden = true;
  function show(data) {
    if (data.attempt != null && data.attempt !== run.attempt) {
      activity.replaceChildren();
      evidence.replaceChildren();
      label.hidden = send.hidden = stop.hidden = publish.hidden = true;
      status.textContent = "This run has a newer attempt. Reopen it to see the current evidence.";
      return;
    }
    state = data;
    activity.replaceChildren(...data.events.map(e =>
      node("li", "Attempt " + e.attempt + " · " + new Date(e.at * 1000).toLocaleTimeString() + " · " +
        (e.kind === "followup" ? "Follow-up received · " : "") + e.message)));
    if (!data.events.length) activity.append(node("li", "Waiting for the coding worker."));
    evidence.replaceChildren();
    const candidate = data.candidate;
    if (candidate) {
      const previous = candidate.review_comparison;
      if (previous) {
        const check = (snapshot) => (snapshot.verification === "patch" ? "Patch check" : "Project check")
          + (snapshot.passed ? " passed" : " failed") + " (exit " + snapshot.exit_code + ")";
        evidence.append(node("h4", "Code changes since attempt " + previous.attempt),
          node("p", check(previous) + " → " + check(candidate)));
        if (previous.unavailable) evidence.append(node("p", previous.unavailable));
        else {
          evidence.append(node("pre", previous.diff || "The two candidate trees are identical."));
          if (previous.truncated) evidence.append(node("p", "Showing the first 64,000 bytes of the diff."));
        }
      }
      evidence.append(node("h4", candidate.verification==="patch" ? "Independent patch check" : "Independent check"),
        node("p", (candidate.passed ? "Passed" : "Failed") + " · exit " + candidate.exit_code),
        node("pre", candidate.output || "No output captured."),
        node("p", candidate.repository + (candidate.base_branch ? " → " + candidate.base_branch : "") + " · base " + candidate.base),
        node("p", "Patch SHA-256 · " + candidate.digest), node("h4", "Changes"), node("pre", candidate.patch));
    }
    if (data.receipt) {
      const link = node("a", "Open pull request #" + data.receipt.number);
      link.href = data.receipt.url; link.target = "_blank"; link.rel = "noopener noreferrer";
      evidence.append(link);
    }
    if (data.webhook) evidence.append(node("p", "GitHub reported " + data.webhook.action + " · " + data.webhook.head));
    label.hidden = send.hidden = !data.can_steer;
    stop.hidden = !data.can_stop;
    publish.hidden = !data.can_publish;
  }
  const dialog = root.closest("dialog");
  const attached = () => root.isConnected && (!dialog || dialog.open);
  async function poll() {
    if (closed || !attached()) return;
    const version = ++sequence;
    try {
      const data = await api(route);
      if (version === sequence && attached()) show(data);
    } catch (e) { if (attached()) status.textContent = e.message; }
    if (version === sequence && !busy && attached() && !closed) timer = setTimeout(poll, 2200);
  }
  async function act(fn, message) {
    if (busy) return;
    busy = true; ++sequence; clearTimeout(timer);
    buttons.forEach(b => { b.disabled = true; });
    try {
      await fn();
      status.textContent = message;
      await refresh();
    } catch (e) { status.textContent = e.message; }
    finally {
      busy = false;
      buttons.forEach(b => { b.disabled = false; });
      if (attached()) {clearTimeout(timer); poll();}
    }
  }
  send.onclick = () => act(async () => {
    await api(route + "/followup", {attempt:run.attempt, text:note.value});
    note.value = "";
  }, "Follow-up queued.");
  stop.onclick = () => act(() => api("runs/" + run.id + "/stop", {attempt:run.attempt}), "Run stopped.");
  publish.onclick = () => act(() => api(route + "/publish", {attempt:run.attempt, digest:state.candidate.digest}),
    "Draft pull request recorded.");
  const cleanup = () => { closed=true; ++sequence; clearTimeout(timer); dialog?.removeEventListener("close", cleanup); };
  dialog?.addEventListener("close",cleanup,{once:true});
  poll();
  return cleanup;
}
