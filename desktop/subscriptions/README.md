# Flywheel model subscriptions

Connect local Hermes coding and pull-request review workflows to GitHub Copilot through the CLI or VS Code, or to an eligible ChatGPT plan through VS Code. Hermes runs the coding tools. Flywheel verifies the patch and records reviewer decisions.

## Connect GitHub Copilot from a terminal

Install GitHub Copilot CLI and Node.js with npm (Node 20.19 or 22.12+). Sign in once with `copilot login`. An existing CLI sign-in can be used immediately. [GitHub CLI setup and authentication](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference#copilot-login-options)

From the repository root, start Flywheel with `./run.sh --copilot-cli` (Windows `run.cmd --copilot-cli`). The launcher installs a matched Copilot SDK and runtime on first use and upgrades older SDK-only installations automatically. The runtime shares your CLI sign-in. Choose a model from your account in the terminal. You can also pass its exact ID with `--copilot-cli MODEL`. Starting with this flag allows your local Hermes runs to send their prompts, project context and tool results through the selected subscription.

For **GitHub Copilot Fusion**, run `./run.sh --copilot-cli fusion`. Flywheel requests the Standard effort level. You can check your account’s Fusion access with `/model` in Copilot CLI. [Choosing a model in Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/choose-a-model)

Open **Setup → Set up Hermes**, select **GitHub Copilot CLI**, choose your checkout, and save. Restart with the same `--copilot-cli` flag to activate the saved worker. Flywheel remembers the model and manages the CLI connection for the lifetime of the launcher. Run the workflow on **Local** as the worker owner. No VS Code window or model endpoint is required. [Copilot SDK authentication](https://docs.github.com/en/copilot/how-tos/copilot-sdk/auth/authenticate)

## Connect a plan through VS Code

1. On the machine that runs the Flywheel launcher, open a local VS Code window (1.105 or later). From the repository root, launch the included extension with `code --new-window --extensionDevelopmentPath="$PWD/desktop/subscriptions" .`. For internal distribution, package this directory with `vsce package` and install the resulting VSIX in desktop VS Code.
2. Run **Flywheel: Connect a model subscription** in the Command Palette. For ChatGPT, sign in through OpenAI and grant plan usage. For Copilot, sign in to GitHub Copilot in VS Code and allow the extension to use its Language Model API. Select a model from the account's catalog and confirm that local workflows may send project text. Keep that window open. To change models, run **Flywheel: Connect a model subscription** again. The current connection stays active until you confirm the new selection.
3. In the local Flywheel console, open **Setup → Set up Hermes**. Choose your checkout and select **ChatGPT / Codex** or **GitHub Copilot** under **AI model**. Flywheel preselects the only connected subscription for a new profile. Click **Refresh connections** if you just connected a plan. **Save Hermes settings** pins the model selected in VS Code. Restart Flywheel to load the saved profile.
4. Use the **Local** target as the worker's owner. The same connection serves that owner's local **Hermes pull request review** runs. Check the [issue and PR intake settings](../../docs/Integrations.md#review-an-incoming-pull-request) if a source should dispatch these runs.

For an operator-managed profile, launch with `./run.sh --hermes-coding /path/to/profile.json --subscription copilot` or use `--subscription chatgpt`. The launcher pins the model selected in VS Code and uses the workspace's local worker owner. To pin the selection in a dedicated file, choose **Copy profile fields** when connecting. Keep the repository, revision, checkout, images and check from the [existing coding profile](../../examples/hermes-coding.json), remove `base_url`, `key_env` and the model network, and use the copied `model` and `subscription` fields. Start that profile without the shortcut.

Choose **Flywheel: Disconnect model subscription** to stop access, including active model requests. **Flywheel: Forget ChatGPT sign-in** removes the saved local sign-in. Revoke the app in ChatGPT settings to remove the provider grant. Copilot access is managed in VS Code and by the user's GitHub organization.

**ChatGPT connection in 0.1.0.** During release testing the VS Code connection listed models and completed sign-in, but inference returned HTTP 502. A connected status confirms model selection. Use a one-line request to check inference before starting a coding run. The separate Codex CLI adapter used for the local trial is outside this release.

## Several ChatGPT accounts on a machine without a browser

Use the headless bridge for benchmark runs on a server without VS Code. Run these commands from the repository root as the same OS user that runs the Flywheel worker.

1. `node desktop/subscriptions/headless.js start a1` prints a sign-in link.
2. Open it in a private window on any device, sign in to ChatGPT account 1, name the agent and approve plan usage. The page then fails to load (`127.0.0.1` is that device, not the server). Copy the full address-bar URL.
3. Pass the URL on standard input to `node desktop/subscriptions/headless.js finish a1`, then send EOF (Ctrl+D after pasting and pressing Enter in a terminal). The code is single use and works only with the secret kept in `pending.json` on the server; the pending sign-in expires after 30 minutes.

Repeat with a new private window for each account. Signing in with an identity already stored under another name is refused. This follows OpenAI's [open-source sign-in guide](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) and its [self-hosted VM note](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms) (finish OAuth where the browser is). Whether the code exchange accepts a pasted redirect for a callback nobody listened on is verified only up to the authorize request; see the pull request.

### Inspect and serve an account

- `node desktop/subscriptions/headless.js status a1` lists the account's model IDs without sending an inference request. This is a catalog command, not a live bridge health check.
- `node desktop/subscriptions/headless.js check a1 MODEL_ID` lists the model IDs and sends one short inference request. Do this before relying on an account. If you omit the model ID, it tries the first ID containing `codex` (case-insensitive), or the first catalog entry if none matches.
- `node desktop/subscriptions/headless.js serve <account> <model>` starts a foreground bridge. For example, run `node desktop/subscriptions/headless.js serve a1 MODEL_ID`, replacing `MODEL_ID` with an exact ID from `status`. If you omit the model argument, `serve` uses the same selection rule as `check`. The bridge listens only on `127.0.0.1` on a port assigned at startup. Each bridge serves exactly one model and rejects requests for any other model.

Only one `serve` process can own an account. Both `status` and `check` refuse to run for that account while its bridge is serving. Even a catalog lookup can refresh the credential and rotate the refresh token, which could invalidate the token held by the live bridge. All three commands use the same per-account lock.

In the profile, `"subscription": {"provider": "chatgpt", "owner": "...", "account": "a1"}` selects the account. The [benchmark harness](../../benchmarks/coding_harness/README.md#several-chatgpt-accounts) picks one account per run from `"accounts": ["a1", "a2"]`. Each bridge used by the pool must serve the profile's configured model; the pool switches accounts, not models.

### Account files

By default, each account has a private directory at `~/.flywheel-subscriptions/accounts/<account>/`. The directories use mode `0700` and the files use mode `0600`:

| File | Purpose |
| --- | --- |
| `pending.json` | Temporary sign-in state created by `start` and consumed by `finish`. |
| `credential.json` | Saved ChatGPT credential, updated when it refreshes. |
| `chatgpt.json` | Private local bridge descriptor written at startup. It can remain after shutdown, so its presence doesn't mean a bridge is running. |
| `serve.lock` | Per-account lock held by `serve`, `status`, or `check` while it runs. |

The accounts share the host ID in `~/.flywheel-subscriptions/host.json`. Credentials stay on the host, outside worker containers. If you set `FLYWHEEL_SUBSCRIPTIONS_DIR` to override the base directory, use the same directory for the bridge and the Flywheel worker.

### Run as a systemd user service

Sign in the account first. The bundled [user unit](flywheel-chatgpt@.service) assumes the checkout is at `~/flywheel`, `node` is on the service's PATH, and the default subscriptions directory is in use. From the checkout root:

```sh
mkdir -p ~/.config/systemd/user
cp desktop/subscriptions/flywheel-chatgpt@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now flywheel-chatgpt@a1.service
```

The instance name (`a1`) is the account name. The service uses the automatic model selection unless you set `FLYWHEEL_CHATGPT_MODEL` in a drop-in for that instance. Use `journalctl --user -u flywheel-chatgpt@a1.service` to see the bridge's ready message and selected model. If the service should run when you're logged out, enable lingering with `loginctl enable-linger "$USER"` where permitted.

### Change a bridge's model

1. Pause new runs and let runs using the account finish. Stop the old bridge with `systemctl --user stop flywheel-chatgpt@a1.service`, or press Ctrl+C if it is running in the foreground. Wait for it to exit before inspecting the account.
2. While stopped, use `status` to find the exact model ID and optionally run `check` with that ID. Wait for `check` to finish before starting the bridge again.
3. For systemd, run `systemctl --user edit flywheel-chatgpt@a1.service` and set the model in the instance drop-in, replacing `MODEL_ID` with the selected ID:

   ```ini
   [Service]
   Environment=FLYWHEEL_CHATGPT_MODEL=MODEL_ID
   ```

   Run `systemctl --user daemon-reload`, then `systemctl --user start flywheel-chatgpt@a1.service`. For a foreground bridge, start `serve` again with the new model ID instead.
4. Confirm the bridge reports the new model, then update any Flywheel profile or benchmark configuration pinned to the old model before resuming runs. For a pool, make sure all accounts in that profile are serving the configured model.

## Plan access and limits

| Choice | How the model is accessed |
| --- | --- |
| ChatGPT / Codex | A separate Flywheel consent grant for the user's eligible ChatGPT plan. OpenAI currently documents Plus and Pro for participating local apps. Only models returned for the authorized account are offered. Codex CLI login files are never imported. See the [OpenAI quickstart](https://developers.openai.com/siwc/quickstart) and [plan usage scope](https://developers.openai.com/siwc/token-sharing-open-source). |
| GitHub Copilot | The official VS Code Language Model API serves the model the user selects. Access depends on the account, organization's policies and remaining allowance. See Microsoft's [Language Model API guide](https://code.visualstudio.com/api/extension-guides/ai/language-model). |
| Claude Code | Download a review brief from a Hermes coding or PR review run. Run **Flywheel: Open review brief in Claude Code** and choose the Markdown file. This opens the user's installed official `claude` client interactively. Sign in there and record feedback or approval in Flywheel. Anthropic restricts third-party routing of personal subscriptions and permits the end user to sign in to its unmodified client. See [Anthropic's credential-use terms](https://code.claude.com/docs/en/legal-and-compliance). |

Flywheel's run ledger uses configured workflow charges and ceilings. Actual allowance, credits, rate limits and any user-enabled overage are controlled by the provider. A disconnected, denied or exhausted subscription fails the model step without switching accounts or falling back to a paid API key. Connection readiness checks do not run inference.

## Corporate workers

In a corporate workspace, set the profile owner to the configured `local_worker_owner`. Explicitly approve the model, the provider's `subscription://chatgpt` or `subscription://copilot` value in `model_urls`, the `none` network, and the local target in the organization policy. Apply repository restrictions as usual. A shared central runner cannot spend a personal subscription. OpenAI documents separate eligibility for paid or remotely hosted apps.

Both connections listen on loopback and use a random session credential in the user's private home directory. Provider credentials stay with the CLI or VS Code. The agent container runs with networking disabled and transports model requests over its standard streams. The worker checks the run owner, target, workflow and live lease before it starts. Each provider request is pinned to the selected model.
