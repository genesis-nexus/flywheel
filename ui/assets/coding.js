// Coding controls are available when the launcher serves both consoles.
export const codingAvailable = () => Boolean(document.querySelector('meta[name="flywheel-launcher"]'));

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

export function mountSetup(root, api) {
  const details = node("details");
  details.append(node("summary", "Check coding setup"));
  const list = node("ul", undefined, "grades");
  details.append(list);
  root.append(details);
  details.ontoggle = async () => {
    if (!details.open) return;
    list.replaceChildren(node("li", "Checking this installation…"));
    try {
      const {checks} = await api("coding/setup");
      list.replaceChildren(...checks.map(c => node("li", (c.ready ? "Ready · " : "Setup needed · ") + c.label + " — " + c.detail)));
    } catch (e) { list.replaceChildren(node("li", e.message)); }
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
    state = data;
    activity.replaceChildren(...data.events.map(e =>
      node("li", "Attempt " + e.attempt + " · " + new Date(e.at * 1000).toLocaleTimeString() + " · " +
        (e.kind === "followup" ? "Follow-up received · " : "") + e.message)));
    if (!data.events.length) activity.append(node("li", "Waiting for the coding worker."));
    evidence.replaceChildren();
    const candidate = data.candidate;
    if (candidate) {
      evidence.append(node("h4", "Independent check"),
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
