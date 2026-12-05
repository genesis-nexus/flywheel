# Flywheel review inbox for Nod

A reviewer can ask a personal bot “What needs my review?” and open Flywheel to inspect the evidence and decide. This local experiment gives [n8n’s Nod](https://github.com/n8n-io/nod) a single Model Context Protocol (MCP) tool, `list_pending_reviews`. It reads the current reviewer’s pending approvals and returns the total, the first ten run IDs with workflow names and attempt numbers, and the link to Approvals.

## What the experiment established

The rehearsal used a disposable Flywheel hub, its demo worker, two reviewer accounts, and [Nod’s actual MCP discovery and call transport](https://github.com/n8n-io/nod/blob/eb59bcef78bf3a85ac179a04bc626ca45be19456/src/providers/discovered/remote.ts). The harness invoked the tool deterministically. Desktop onboarding, natural-language tool selection and model-generated replies still need a user trial.

| Event | Observed in the bot connection |
| --- | --- |
| Before any work | An empty inbox |
| Two runs reach review, one for each reviewer | One run ID at attempt 1. The response omits briefs, artifacts and the other reviewer’s run |
| Assigned reviewer requests changes | The same run ID returns at attempt 2 when ready again |
| Assigned reviewer approves attempt 2 | An empty inbox. The other reviewer’s run still awaits review |
| Invalid connection token or call to an approval tool | Access or tool call rejected |
| Hub stops | An explicit unavailable error |

**Design finding.** A bot can answer a queue question directly and leave the evidence and decision in the existing console. Each read sees the latest attempt, so there is no second queue to synchronize. The bridge currently holds a Flywheel reviewer credential and reads the broader `/api/state` response before selecting the inbox fields. A dedicated inbox-only Flywheel grant and endpoint would reduce that access before deploying this for multiple users.

## Try the prompt in Nod

Use Node.js 24.21+ and a local disposable Flywheel workspace. Start Flywheel with its normal launcher, and sign in as the assigned reviewer in the central console. In a separate terminal set the following environment variables privately.

| Variable | Value |
| --- | --- |
| `FLYWHEEL_CENTRAL_URL` | The local **central** console origin. Defaults to `http://127.0.0.1:7400` |
| `FLYWHEEL_REVIEWER_TOKEN` | Token for the designated test reviewer |
| `NOD_BRIDGE_TOKEN` | A separate random secret of at least 32 characters, used only for this test connection |
| `NOD_BRIDGE_PORT` | Optional local port. Defaults to 7460 |

1. From this directory, run `npm ci --ignore-scripts`, then `npm start`. The bridge binds to IPv4 loopback. Use one bridge and one connection token per reviewer.
2. In Nod on the same host, choose **Apps → Connect MCP**. Enter the printed endpoint (normally `http://127.0.0.1:7460/mcp`), choose **access token**, and enter **only the bridge token** in the private setup dialog. A containerized Nod server has its own loopback and needs a different network setup. [Nod connection guide](https://github.com/n8n-io/nod/blob/eb59bcef78bf3a85ac179a04bc626ca45be19456/docs/src/content/docs/connect/mcp-api-cli.md)
3. Start a **Delivery review** in Flywheel and assign the test reviewer. Ask Nod “Which Flywheel runs are waiting for my review, and which attempt is each on?” Follow the Approvals link using your signed-in reviewer session. Request changes or approve in Flywheel, then ask Nod again. A configured model may receive the returned workflow names and IDs.
4. Stop the bridge with Ctrl+C and remove the test connection from Nod.

## Reproduce the model-free rehearsal

Build Flywheel with `cargo build --locked -p flywheel` from the repository root and install the example’s npm dependencies. Use Node.js 24.21+ and a separate checkout of Nod at the tested revision. For a lightweight POSIX setup, install just the libraries imported by its transport in an empty temporary directory:

```sh
trial=$(mktemp -d)
git clone https://github.com/n8n-io/nod.git "$trial/nod"
git -C "$trial/nod" checkout --detach eb59bcef78bf3a85ac179a04bc626ca45be19456
npm install --prefix "$trial/deps" --ignore-scripts @modelcontextprotocol/sdk@1.32.1 typebox@1.4.4 zod@4.6.7
ln -s "$trial/deps/node_modules" "$trial/nod/node_modules"
npm ci --prefix examples/nod-review-bot --ignore-scripts
node examples/nod-review-bot/rehearse.mjs target/debug/flywheel "$trial/nod"
```

The harness creates its own credentials and database, starts the services on loopback and removes its temporary workspace on exit. It requires no model key, corporate connection or signed-in Nod desktop.
