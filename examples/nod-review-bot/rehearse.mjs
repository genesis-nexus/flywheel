// Drive Nod's upstream MCP client against a disposable Flywheel hub and worker.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";

const [binaryPath, nodCheckout] = process.argv.slice(2);
if (!binaryPath || !nodCheckout) throw new Error("Usage: node rehearse.mjs FLYWHEEL_BINARY NOD_CHECKOUT");
const binary = resolve(binaryPath);
const remote = pathToFileURL(resolve(nodCheckout, "src/providers/discovered/remote.ts"));
const {createDiscoveredTransport, ownerAddress, ownerFetch} = await import(remote);
const dir = await mkdtemp(join(tmpdir(), "flywheel-nod-"));
const children = [];
const token = () => randomBytes(32).toString("hex");
const [owner, reviewer, other, worker, key] = Array.from({length: 5}, token);
const bridgeProgram = fileURLToPath(new URL("server.mjs", import.meta.url));

function start(program, args, settings) {
  const env = {PATH: process.env.PATH, ...settings};
  if (process.env.SystemRoot) env.SystemRoot = process.env.SystemRoot;
  const child = spawn(program, args, {env, stdio: ["ignore", "ignore", "inherit"]});
  children.push(child);
  return child;
}
async function port() {
  const s = createServer();
  s.listen(0, "127.0.0.1");
  await once(s, "listening");
  const result = s.address().port;
  await new Promise(resolve => s.close(resolve));
  return result;
}
async function until(read, ready) {
  for (let i = 0; i < 100; i++) {
    const result = await read();
    if (ready(result)) return result;
    await delay(100);
  }
  throw new Error("Timed out waiting for the expected state");
}
async function stop(child) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  const exit = once(child, "exit");
  child.kill();
  await exit;
}

try {
  const hub = "http://127.0.0.1:" + await port();
  const adapters = {demo: {type: "demo"}};
  const users = [{id:"owner", role:"editor", token:owner, central_token:worker},
    {id:"reviewer", role:"reviewer", token:reviewer}, {id:"other", role:"reviewer", token:other}]
    .map(user => ({...user, budget_cents:50}));
  await writeFile(join(dir, "config.json"), JSON.stringify({users, adapters}), {mode:0o600});
  await writeFile(join(dir, "registry.json"), JSON.stringify(adapters));
  const authority = start(binary, ["hub"], {FLYWHEEL_CONFIG:join(dir, "config.json"), FLYWHEEL_DB:join(dir, "db"),
    FLYWHEEL_BIND:new URL(hub).host});
  await until(() => fetch(hub + "/mode").catch(() => null), r => r?.ok);
  start(binary, ["runtime"], {FLYWHEEL_LOCAL_ADAPTERS:join(dir, "registry.json"), FLYWHEEL_CENTRAL_URL:hub,
    FLYWHEEL_WORKER_TOKEN:worker});
  const bridgePort = await port();
  start(process.execPath, [bridgeProgram], {NOD_BRIDGE_PORT:String(bridgePort), NOD_BRIDGE_TOKEN:key,
    FLYWHEEL_CENTRAL_URL:hub, FLYWHEEL_REVIEWER_TOKEN:reviewer});
  const mcp = "http://127.0.0.1:" + bridgePort + "/mcp";
  await until(() => fetch(mcp, {method:"POST"}).catch(() => null), r => r?.status === 401);
  const client = createDiscoveredTransport(ownerFetch(mcp), async url => (await ownerAddress(mcp)(url)).url.href);
  const headers = {Authorization:"Bearer " + key};
  const tool = "list_pending_reviews";
  const catalog = await client.listTools(mcp, headers);
  assert.deepEqual(catalog.tools.map(t => t.name), [tool]);
  assert.equal(catalog.tools[0].annotations.readOnlyHint, true);
  const inbox = async () => JSON.parse((await client.callTool(mcp, headers, tool, {})).content[0].text);
  assert.equal((await inbox()).total, 0);
  await assert.rejects(client.listTools(mcp, {Authorization:"Bearer invalid"}));
  await assert.rejects(client.callTool(mcp, headers, "approve", {}));
  async function api(path, bearer, body) {
    const r = await fetch(hub + path, {method:body ? "POST" : "GET", headers:{
      Authorization:"Bearer " + bearer, "Content-Type":"application/json"}, body:JSON.stringify(body)});
    assert.equal(r.status, 200, path);
    return r.json();
  }
  async function launch(assigned) {
    return api("/api/runs", owner, {template_id:"delivery", reviewer:assigned, target:"central",
      brief:"Private demo brief for " + assigned});
  }
  async function inReview(id, attempt) {
    return until(() => api("/api/runs/" + id, owner), r => r.status === "review" && r.attempt === attempt);
  }
  const first = await launch("reviewer");
  const unrelated = await launch("other");
  let current = await inReview(first.id, 1);
  await inReview(unrelated.id, 1);
  function checkInbox(result, attempt) {
    assert.deepEqual(result, {total:1, pending:[{id:first.id, workflow:"Delivery review", attempt}],
      open:hub + "/#/approvals"});
  }
  checkInbox(await inbox(), 1);
  const decide = (r, decision) => api("/api/runs/" + r.id + "/decision", reviewer,
    {decision, note:"Clarify the verification step.", attempt:r.attempt, cursor:r.cursor});
  await decide(current, "revise");
  current = await inReview(first.id, 2);
  checkInbox(await inbox(), 2);
  await decide(current, "approve");
  assert.equal((await inbox()).total, 0);
  assert.equal((await api("/api/runs/" + unrelated.id, owner)).status, "review");
  await stop(authority);
  await assert.rejects(inbox(), /inbox unavailable/);
  console.log("PASS: discovery, empty inbox, invalid token, unavailable write tool, reviewer isolation, revision, approval and hub outage.");
} finally {
  for (const child of children.reverse()) await stop(child);
  await rm(dir, {recursive:true, force:true});
}
