// The local launcher verifies the GitHub connection and keeps its credentials on this computer.
export async function mountPublishing(root, api) {
  try {
    render(await api("coding/publisher"));
  } catch (error) {
    root.textContent = error.message;
  }

  function render(connection) {
    if (!root.isConnected) return;
    if (!connection.editable) {
      root.textContent = (connection.active ? "Draft PR publishing is enabled. " : "") +
        "Open the local developer workspace to edit publishing. If you started with --github-publisher, the launcher profile manages this connection.";
      return;
    }
    if (!connection.repository && !connection.target) {
      root.innerHTML = '<p>Choose and save a project folder in the Hermes worker first. Flywheel uses that repository for draft pull requests.</p>' +
        '<button type="button" class="primary" data-action="coding-worker">Configure worker</button>';
      return;
    }
    const connectLink = '<a href="/intake?setup=publishing">Connect a GitHub account</a>';
    if (connection.manage_connections && !connection.target && !connection.connections.length) {
      root.innerHTML = '<p>Choose a GitHub account with access to <strong></strong>. To publish draft pull requests, grant read and write access to Contents and Pull requests.</p>' + connectLink;
      root.querySelector("strong").textContent = connection.repository;
      return;
    }
    root.innerHTML = `<form>
      <p id="publisher-state" class="worker-state" role="status"></p>
      <section class="form-section">
        <label>Publish using<select name="auth_method">
          <option value="app">GitHub App</option><option value="pat">Personal access token</option>
        </select></label>
        ${connection.manage_connections ? '<p id="publisher-account" class="form-description"></p>' + connectLink : ""}
        <fieldset id="publisher-app" class="worker-fieldset" aria-label="GitHub App credentials">
        <p class="form-description">Install your App on <strong id="publisher-repo"></strong> with read and write access to Contents and Pull requests.
          In the App settings, copy the App ID and generate a private key.</p>
        <details class="form-disclosure"><summary>Create a GitHub App</summary>
          <p class="form-description">Open the registration form for the account that owns the repository. The publishing permissions are preselected.
            After creating the App, choose <strong>Install App</strong> and select this repository.</p>
          <a id="publisher-personal" target="_blank" rel="noreferrer">Personal account</a> ·
          <a id="publisher-org" target="_blank" rel="noreferrer">Repository organization</a>
        </details>
        <div class="form-fields">
          <label>App ID<input name="app_id" inputmode="numeric" pattern="[1-9][0-9]*" maxlength="20" required></label>
          <label>Private key (.pem)<input name="pem" type="file" class="file-picker" accept=".pem"><small id="publisher-key-help"></small></label>
        </div>
        </fieldset>
        <fieldset id="publisher-pat" class="worker-fieldset" aria-label="Token credentials" hidden disabled>
          <p class="form-description">Select <strong id="pat-repo"></strong> and grant <strong>Contents</strong> and <strong>Pull requests</strong> read and write access.
            <a id="create-pat" target="_blank" rel="noreferrer">Create a fine-grained token</a></p>
          <label>Personal access token<input name="pat" type="password" autocomplete="new-password" maxlength="4096" aria-describedby="pat-help"></label>
          <small id="pat-help" class="form-description"></small>
        </fieldset>
      </section>
      <details class="form-section form-disclosure">
        <summary>Target branch and webhook updates</summary>
        <label>Target branch<input name="branch" placeholder="Repository default" maxlength="255"></label>
        <label class="worker-key-option"><input name="webhooks" type="checkbox">Receive GitHub webhook updates</label>
        <div id="publisher-webhook" hidden>
          <p class="form-description" id="publisher-webhook-help"></p>
          <label>Webhook secret<input name="secret" type="password" minlength="24" maxlength="4096" autocomplete="new-password"><small id="publisher-secret-help"></small></label>
        </div>
      </details>
      <p id="publisher-error" class="form-error" role="alert"></p>
      <div class="form-footer">
        <button type="button" class="text-button" id="publisher-disconnect">Disconnect</button>
        <button type="submit" class="primary">Verify and save</button>
      </div>
    </form>`;
    const form = root.querySelector("form");
    const fields = form.elements;
    const status = root.querySelector("#publisher-state");
    const problem = root.querySelector("#publisher-error");
    const repository = connection.repository || connection.target;
    root.querySelector("#publisher-repo").textContent = repository;
    const registration = "/settings/apps/new?" + new URLSearchParams({
      url:"https://github.com/" + repository, description:"Publish reviewed Flywheel changes as draft pull requests",
      public:"false", contents:"write", pull_requests:"write", webhook_active:"false"
    });
    root.querySelector("#publisher-personal").href = "https://github.com" + registration;
    root.querySelector("#publisher-org").href = "https://github.com/organizations/" + encodeURIComponent(repository.split("/")[0]) + registration;
    root.querySelector("#pat-repo").textContent = repository;
    root.querySelector("#create-pat").href = "https://github.com/settings/personal-access-tokens/new?" + new URLSearchParams({
      name:"Flywheel draft PRs", target_name:repository.split("/")[0], contents:"write", pull_requests:"write"
    });
    for (const choice of connection.connections || []) {
      fields.auth_method.add(new Option("Use " + choice.label, "saved/" + choice.id), fields.auth_method.options[0]);
    }
    if (connection.manage_connections) {
      for (const method of ["app","pat"]) {
        const option = fields.auth_method.querySelector(`option[value="${method}"]`);
        if (!connection.target || method !== connection.auth_method) option.remove();
        else option.textContent = "Saved publishing credential";
      }
      root.querySelector("#publisher-account").textContent = "Draft pull requests will target " + repository + ". The connection needs write access to Contents and Pull requests.";
    }
    fields.auth_method.value = !connection.target && connection.connections?.length ?
      "saved/" + connection.connections[0].id : connection.auth_method || "app";
    const chosen = new URLSearchParams(location.search).get("connection");
    if (connection.connections?.some(c=>c.id===chosen)) fields.auth_method.value = "saved/" + chosen;
    fields.app_id.value = connection.app_id;
    fields.branch.value = connection.branch_override;
    fields.webhooks.checked = connection.webhooks;
    const target = connection.target + " → " + connection.base_branch;
    status.textContent = connection.target && connection.target !== connection.repository
      ? "The worker repository changed. Verify the connection for the new repository."
      : connection.target && connection.pending ? "Saved for " + target + ". Restart Flywheel, then start a new coding run."
      : connection.target ? "Publishing to " + target
      : connection.pending ? "Disconnected for the next launch. Restart Flywheel to apply."
      : "Connect GitHub so reviewers can open approved changes as draft pull requests.";
    problem.textContent = connection.error;
    const disconnect = root.querySelector("#publisher-disconnect");
    disconnect.hidden = !connection.target;
    const button = form.querySelector('[type="submit"]');
    function updateFields() {
      const pat = fields.auth_method.value === "pat";
      const saved = fields.auth_method.value.startsWith("saved/");
      const appFields = root.querySelector("#publisher-app");
      const patFields = root.querySelector("#publisher-pat");
      appFields.hidden = appFields.disabled = pat || saved;
      patFields.hidden = patFields.disabled = !pat;
      const same = pat ? connection.auth_method === "pat" && connection.target === connection.repository
        : Boolean(connection.app_id && fields.app_id.value === connection.app_id);
      fields.pem.required = !saved && !pat && !same;
      fields.pat.required = pat && !same;
      root.querySelector("#pat-help").textContent = same && pat ? "Leave blank to keep the saved token." :
        "Flywheel checks access now. GitHub checks write permissions when you publish.";
      root.querySelector("#publisher-key-help").textContent = same ? "Choose a file only to replace the saved key." : "";
      root.querySelector("#publisher-webhook").hidden = fields.secret.disabled = !fields.webhooks.checked;
      const webhookSettings = pat ? "In your repository settings, add a webhook and choose application/json." :
        "Open the webhook settings for your GitHub App.";
      root.querySelector("#publisher-webhook-help").textContent = webhookSettings +
        " Enter a public HTTPS URL routed to this launcher’s /webhooks/github endpoint. Subscribe to pull request events. Include issues events for issue intake.";
      fields.secret.required = fields.webhooks.checked && !(same && connection.webhooks);
      root.querySelector("#publisher-secret-help").textContent = same && connection.webhooks
        ? "Leave blank to keep the saved secret." : "Use the same secret on GitHub, at least 24 characters.";
    }
    updateFields();
    fields.auth_method.onchange = () => {
      fields.secret.value = fields.pat.value = fields.pem.value = "";
      fields.webhooks.checked = fields.auth_method.value === connection.auth_method && connection.webhooks;
      problem.textContent = "";
      updateFields();
    };
    fields.app_id.oninput = fields.webhooks.onchange = updateFields;
    form.addEventListener("invalid", event => {
      const section = event.target.closest("details");
      if (section) section.open = true;
    }, true);

    async function save(action) {
      if (form.dataset.busy) return;
      const pat = fields.auth_method.value === "pat";
      const file = fields.auth_method.value === "app" && fields.pem.files[0];
      if (action === "connect" && file?.size > 16384) {
        problem.textContent = "Choose the .pem private key downloaded from GitHub (up to 16 KB).";
        return;
      }
      const payload = {action, repository:connection.repository, auth_method:fields.auth_method.value,
        ...(pat ? {pat:fields.pat.value.trim()} : {app_id:fields.app_id.value}),
        branch_override:fields.branch.value.trim(), webhooks:fields.webhooks.checked, webhook_secret:fields.secret.value};
      if (fields.auth_method.value.startsWith("saved/")) {
        payload.connection = fields.auth_method.value.slice(6);
      }
      const controls = [...fields].filter(field => !field.disabled);
      form.dataset.busy = "true";
      controls.forEach(field => { field.disabled = true; });
      const previousStatus = status.textContent;
      problem.textContent = "";
      status.textContent = action === "connect" ? "Checking repository access and the target branch with GitHub…" : "Saving changes…";
      try {
        if (action === "connect" && file) payload.private_key_pem = await file.text();
        render(await api("coding/publisher", action === "connect" ? payload : {action}));
      } catch (error) {
        status.textContent = previousStatus;
        problem.textContent = error.message;
      } finally {
        controls.forEach(field => { field.disabled = false; });
        delete form.dataset.busy;
      }
    }
    form.onsubmit = event => { event.preventDefault(); event.stopPropagation(); save("connect"); };
    button.disabled = !connection.repository;
    disconnect.onclick = () => {
      if (window.confirm("Disconnect GitHub publishing from Flywheel on the next launch?")) save("disconnect");
    };
  }
}
