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

For benchmark runs on a server. Each account has its own directory under `~/.flywheel-subscriptions/accounts/<name>/` (credential, bridge descriptor, all `0700`/`0600`), its own bridge, and nothing is shared between accounts except the machine's host ID. Containers never see tokens.

1. `node desktop/subscriptions/headless.js start a1` prints a sign-in link.
2. Open it in a private window on any device, sign in to ChatGPT account 1, name the agent and approve plan usage. The page then fails to load (127.0.0.1 is that device, not the server). Copy the full address-bar URL.
3. `printf %s 'THE-URL' | node desktop/subscriptions/headless.js finish a1`. The code is single use and works only with the secret kept in `pending.json` on the server; the pending sign-in expires after 10 minutes.
4. `node desktop/subscriptions/headless.js check a1` lists the account's models and sends one short request. Do this before relying on an account.
5. Run the bridge: `node desktop/subscriptions/headless.js serve a1 [MODEL]`, or the `flywheel-chatgpt@.service` systemd user unit. A lock file stops a second bridge from refreshing the same account.

Repeat with a new private window for each account. Signing in with an identity already stored under another name is refused. In the profile, `"subscription": {"provider": "chatgpt", "owner": "...", "account": "a1"}` selects the account; the benchmark picks one per run from `"accounts": ["a1", "a2"]` (see `benchmarks/coding_harness/README.md`). This follows OpenAI's [open-source sign-in guide](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) and its [self-hosted VM note](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms) (finish OAuth where the browser is). Whether the code exchange accepts a pasted redirect for a callback nobody listened on is verified only up to the authorize request; see the pull request.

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
