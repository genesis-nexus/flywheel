#!/usr/bin/env node
// Headless ChatGPT plan sign-in and bridge for a machine without a browser (a VPS), one directory per account.
//
//   node headless.js start  ACCOUNT               print the sign-in link
//   node headless.js finish ACCOUNT               read the address-bar URL from stdin and store the credential
//   node headless.js serve  ACCOUNT [MODEL]       run this account's bridge (writes accounts/ACCOUNT/chatgpt.json)
//   node headless.js status ACCOUNT               show model catalog; `check` sends a one-line request
//   node headless.js usage [ACCOUNT]              report local usage from the retained logs, not remaining quota
//
// The sign-in page redirects to http://127.0.0.1:<port>/auth/callback, which no one listens on. The browser shows a
// connection error; the user copies the full address-bar URL and passes it to `finish`. The PKCE verifier, state and
// nonce stay in accounts/ACCOUNT/pending.json (0600) until then, so the pasted URL alone is useless.
// Exactly one `serve` process may own an account: refresh tokens rotate and each refresh replaces the stored one.
const crypto = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const chatgpt = require('./chatgpt');
const bridge = require('./bridge');

const base = path.resolve(process.env.FLYWHEEL_SUBSCRIPTIONS_DIR || path.join(os.homedir(), '.flywheel-subscriptions'));
const NAME = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const random = () => crypto.randomBytes(32).toString('base64url');
const PENDING_SECONDS = 1800;

function accountDir(account) {
  if (!NAME.test(account || '')) throw new Error('Account names use a-z, 0-9, _ and -, up to 32 characters.');
  return path.join(base, 'accounts', account);
}

async function privateDir(dir) {
  await fs.mkdir(dir, {recursive:true, mode:0o700});
  // Walk from the directory up to base and stop there. Both are absolute and normalized, so this always ends.
  for (let d = path.resolve(dir); d === base || d.startsWith(base + path.sep); d = path.dirname(d)) {
    await fs.chmod(d, 0o700);
    if (d === base) break;
  }
}

async function writeJson(file, value) {
  const tmp = file + '.' + crypto.randomUUID() + '.tmp';
  await fs.writeFile(tmp, JSON.stringify(value), {mode:0o600, flag:'wx'});
  await fs.rename(tmp, file);
}

async function readJson(file) {
  try { return JSON.parse(await fs.readFile(file, 'utf8')); }
  catch (error) { if (error.code === 'ENOENT') return null; throw error; }
}

// One host ID for this machine, chosen once before the first sign-in and shared by its accounts.
async function hostId() {
  await privateDir(base);
  const file = path.join(base, 'host.json');
  let record = await readJson(file);
  if (!record?.id) { record = {id:'urn:uuid:' + crypto.randomUUID()}; await writeJson(file, record); }
  return record.id;
}

function authorizeUrl({client, host, redirect, state, nonce, verifier}) {
  const params = new URLSearchParams({client_id:client || 'dynamic_agent_client', ext_agent_host_id:host,
    response_type:'code', redirect_uri:redirect, scope:'openid profile email offline_access resource.invoke ' + chatgpt.usageScope,
    resource:chatgpt.resource, state, nonce, code_challenge_method:'S256',
    code_challenge:crypto.createHash('sha256').update(verifier).digest('base64url')});
  if (!client) params.set('agent_name_hint', 'Flywheel');
  return chatgpt.issuer + '/api/accounts/authorize?' + params;
}

async function start(account, now = Date.now()) {
  const dir = accountDir(account);
  await privateDir(dir);
  const existing = await readJson(path.join(dir, 'credential.json'));
  const pending = {state:random(), nonce:random(), verifier:random(), host:await hostId(),
    redirect:'http://127.0.0.1:' + (1024 + crypto.randomInt(60000)) + '/auth/callback', client:existing?.client, created:now};
  await writeJson(path.join(dir, 'pending.json'), pending);
  return authorizeUrl(pending);
}

// Storing a credential replaces the refresh token, so finish takes the account lock like serve and refreshFor:
// a sign-in can never rotate a token while a bridge serves this account. The lock comes before pending.json is
// read, so a refused finish leaves the waiting sign-in intact.
async function finish(account, pasted, now = Date.now()) {
  const dir = accountDir(account);
  const unlock = await lockAccount(account);
  try {
    const pending = await readJson(path.join(dir, 'pending.json'));
    if (!pending || now - pending.created > PENDING_SECONDS * 1000) throw new Error('No sign-in is waiting for this account, or it expired. Run start again.');
    let url;
    try { url = new URL(String(pasted).trim()); } catch { throw new Error('That is not a URL. Paste the full address-bar text.'); }
    const expected = new URL(pending.redirect);
    if (url.protocol !== expected.protocol || url.hostname !== '127.0.0.1' || url.port !== expected.port || url.pathname !== expected.pathname)
      throw new Error('This URL is not the redirect for the waiting sign-in. Run start again and use the new link.');
    const query = url.searchParams;
    if (query.get('state') !== pending.state) throw new Error('Sign-in state does not match. Run start again.');
    await fs.rm(path.join(dir, 'pending.json'), {force:true});  // a code is single use
    if (query.has('error') || !query.get('code')) throw new Error('ChatGPT sign-in was declined or expired.');
    const client = query.get('client_id') || pending.client;
    if (!client || client === 'dynamic_agent_client' || (pending.client && client !== pending.client))
      throw new Error('ChatGPT returned a different registration.');
    const data = await chatgpt.grant({grant_type:'authorization_code', client_id:client, code:query.get('code'),
      code_verifier:pending.verifier, redirect_uri:pending.redirect});
    const jwks = await (await chatgpt.request(chatgpt.issuer + '/.well-known/jwks.json')).json();
    const subject = chatgpt.identity(data.id_token, jwks.keys, client, pending.nonce);
    const previous = await readJson(path.join(dir, 'credential.json'));
    if (previous?.client === client && previous.subject !== subject) throw new Error('ChatGPT account changed for this registration.');
    // Another account name must not hold the same ChatGPT identity.
    for (const name of await fs.readdir(path.join(base, 'accounts')).catch(() => [])) {
      if (name === account) continue;
      const other = await readJson(path.join(base, 'accounts', name, 'credential.json'));
      if (other?.subject === subject) throw new Error('This ChatGPT account is already stored as "' + name + '".');
    }
    const saved = {...chatgpt.credential(data), client, subject, id:data.id_token};
    await writeJson(path.join(dir, 'credential.json'), saved);
    await fs.rm(path.join(dir, 'session.json'), {force:true});  // a fresh sign-in revives a seat marked needs_login
    return {account, subject_prefix:subject.slice(0, 6), expires_in:data.expires_in};
  } finally {
    await unlock();
  }
}

// The bridge was written for VS Code SecretStorage and globalState. Back both with this account's files.
function fileContext(account) {
  const dir = accountDir(account);
  const files = {chatgpt:path.join(dir, 'credential.json')};
  const state = {chatgptHost:null, chatgptRegistration:null};
  return {
    dir,
    secrets:{
      get:async key => { const v = await readJson(files[key]); return v ? JSON.stringify(v) : undefined; },
      store:async (key, value) => writeJson(files[key], JSON.parse(value)),
      delete:async key => fs.rm(files[key], {force:true})},
    globalState:{
      get:key => key === 'chatgptHost' ? state.host : state[key],
      update:async () => {}},
    init:async function () {
      state.host = await hostId();
      state.chatgptRegistration = (await readJson(files.chatgpt))?.client;
    }};
}

async function open(account) {
  const ctx = fileContext(account);
  if (!(await readJson(path.join(ctx.dir, 'credential.json')))) throw new Error('Account "' + account + '" has no credential. Run start and finish.');
  await ctx.init();
  const needsLogin = async () => { throw Object.assign(new Error('Account "' + account + '" needs a new sign-in (start/finish).'), {needsLogin:true}); };
  return {ctx, ...await chatgpt.connect(ctx, needsLogin)};
}

// A refresh the provider rejected needs a person, so it is recorded next to the credential (0600) and stays
// until a refresh or a sign-in succeeds. serve refuses to start past it instead of serving a dead seat.
const sessionFile = account => path.join(accountDir(account), 'session.json');
const needsSignIn = account => new Error('Account "' + account + '" needs a new sign-in: run `node headless.js start ' + account +
  '`, then `node headless.js finish ' + account + '`.');

async function recordSession(account, err) {
  if (!err) return fs.rm(sessionFile(account), {force:true});
  const code = [err.providerCode, err.code].find(v => typeof v === 'string' && /^[a-z0-9_.-]{1,64}$/i.test(v)) || 'rejected';
  await writeJson(sessionFile(account), {needs_login:true,
    reason:(Number.isInteger(err.status) ? 'status ' + err.status : 'no status') + ', ' + code, at:new Date().toISOString()});
}

// The grant, the store and the marker in one place. Inside serve it uses the serving connection's refresh;
// called on its own it takes the account lock first, so it can never rotate a token a bridge is serving.
async function refreshFor(account, refresh = null) {
  const unlock = refresh ? null : await lockAccount(account);
  try {
    if (!refresh) ({refresh} = await open(account));
    let result;
    try { result = await refresh(); }
    catch (err) {
      if (err?.needsLogin) await recordSession(account, err);
      throw err;
    }
    await recordSession(account, null);
    return result;
  } finally {
    await unlock?.();
  }
}

// Every command that can refresh the credential takes this lock first: refresh tokens rotate, so two processes
// refreshing the same account invalidate each other. A lock whose process is gone is stale and is replaced.
async function lockAccount(account) {
  const dir = accountDir(account);
  await privateDir(dir);
  const lock = path.join(dir, 'serve.lock');
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await fs.writeFile(lock, String(process.pid), {flag:'wx', mode:0o600});
      return () => fs.rm(lock, {force:true});
    } catch (error) {
      if (error.code !== 'EEXIST') throw error;
      const pid = Number(await fs.readFile(lock, 'utf8').catch(() => '0'));
      if (pid > 0) {
        try { process.kill(pid, 0); } catch (e) { if (e.code !== 'ESRCH') throw e; await fs.rm(lock, {force:true}); continue; }
        throw new Error('Account "' + account + '" is already served by process ' + pid);
      }
      await fs.rm(lock, {force:true});
    }
  }
  throw new Error('Could not lock account "' + account + '"');
}

async function serve(account, wanted) {
  const unlock = await lockAccount(account);
  let onSignal;
  try {
    if ((await readJson(sessionFile(account)))?.needs_login) throw needsSignIn(account);
    let opened;
    try { opened = await open(account); }
    catch (err) {
      if (!err?.needsLogin) throw err;
      await recordSession(account, err);
      throw needsSignIn(account);
    }
    const {ctx, models, complete, refresh} = opened;
    const model = wanted || models.find(m => /codex/i.test(m.id))?.id || models[0]?.id;
    if (!model || (wanted && !models.some(m => m.id === wanted))) throw new Error('Model not available to this account: ' + (wanted || '(none)'));
    let finish;
    const finished = new Promise(resolve => { finish = resolve; });
    onSignal = () => finish(null);
    process.once('SIGINT', onSignal); process.once('SIGTERM', onSignal);
    // A rejected refresh, from the route or from a completion's 401 retry, ends this process once the
    // reply has gone out: a dead seat should stop its unit, not answer 502 for ever.
    const dead = err => {
      if (err?.needsLogin) finish(err);
      throw err;
    };
    const served = (body, signal) => complete(body, signal).catch(async err => {
      if (err?.needsLogin) await recordSession(account, err);
      return dead(err);
    });
    const renew = () => refreshFor(account, refresh).catch(dead);
    const connection = await bridge.listen(ctx.dir, 'chatgpt', model, served, account, renew);
    console.error('ChatGPT account ' + account + ' ready · ' + model);
    const reason = await finished;
    if (reason) {
      // Let the reply that carried the rejection go out first, but never wait long on a dead seat.
      let timer;
      await Promise.race([connection.idle(), new Promise(resolve => { timer = setTimeout(resolve, 5000); })]);
      clearTimeout(timer);
    }
    await connection.stop();
    if (reason) throw needsSignIn(account);
  } finally {
    if (onSignal) { process.removeListener('SIGINT', onSignal); process.removeListener('SIGTERM', onSignal); }
    await unlock();
  }
}

async function inspect(account, command, extra) {
  const unlock = await lockAccount(account);
  try {
    const {models, complete} = await open(account);
    console.log(JSON.stringify({account, models:models.map(m => m.id)}));
    if (command === 'check') {
      const model = extra || models.find(m => /codex/i.test(m.id))?.id || models[0].id;
      const result = await complete({model, messages:[{role:'user', content:'Reply with the single word: ok'}]}, AbortSignal.timeout(120000));
      console.log(JSON.stringify({model, reply:String(result.content ?? '').slice(0, 80), usage:result.usage}));
    }
  } finally {
    await unlock();
  }
}

const TOKEN_FIELDS = ['prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens'];
const emptyUsage = () => ({requests:0, prompt_tokens:0, completion_tokens:0, total_tokens:0, cached_tokens:0,
  rate_limits:0, last_429:null, unknown_usage:0});

async function readUsageLog(file) {
  const {O_RDONLY, O_NOFOLLOW, O_NONBLOCK} = fs.constants;
  let handle;
  try {
    handle = await fs.open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if ((await handle.stat()).isFile()) return await handle.readFile('utf8');
  } catch (error) {
    if (!['ENOENT', 'ELOOP'].includes(error.code)) throw error;
  } finally { await handle?.close(); }
  return '';
}

async function summarizeUsage(dir, account, now) {
  const result = {account, last_24h:emptyUsage(), all_time:emptyUsage()};
  // Read the backup first so a concurrent rename cannot count the same file twice.
  for (const name of ['usage.jsonl.1', 'usage.jsonl']) {
    const log = await readUsageLog(path.join(dir, name));
    for (const line of log.split('\n')) {
      if (!line) continue;
      let row;
      try { row = JSON.parse(line); } catch { continue; } // An append may be in progress.
      if (![200, 401, 403, 429, 502].includes(row?.status) || typeof row.ts !== 'string') continue;
      const ts = Date.parse(row.ts);
      if (!Number.isFinite(ts)) continue;
      const counts = TOKEN_FIELDS.map(key => Number.isSafeInteger(row[key]) && row[key] >= 0 ? row[key] : null);
      const windows = [result.all_time];
      if (ts >= now - 86400000 && ts <= now) windows.push(result.last_24h);
      for (const window of windows) {
        window.requests++;
        for (const [i, key] of TOKEN_FIELDS.entries()) window[key] += counts[i] ?? 0;
        if (counts.every(count => count === null)) window.unknown_usage++;
        if (row.status === 429) {
          window.rate_limits++;
          if (window.last_429 === null || ts > Date.parse(window.last_429)) window.last_429 = new Date(ts).toISOString();
        }
      }
    }
  }
  return result;
}

async function usage(account) {
  // No account lock, credential reads or provider calls: usage is local and read-only.
  const now = Date.now();
  if (account !== undefined) {
    const report = await summarizeUsage(accountDir(account), account, now);
    console.log(JSON.stringify(report));
    return;
  }
  const root = path.join(base, 'accounts');
  const entries = await fs.readdir(root, {withFileTypes:true}).catch(error => {
    if (error.code !== 'ENOENT') throw error;
    return [];
  });
  for (const name of entries.filter(entry => entry.isDirectory() && NAME.test(entry.name)).map(entry => entry.name).sort()) {
    console.log(JSON.stringify(await summarizeUsage(accountDir(name), name, now)));
  }
  // Desktop connections share the base directory and do not name an account.
  const desktop = await summarizeUsage(base, null, now);
  if (desktop.all_time.requests) console.log(JSON.stringify(desktop));
}

async function main(argv) {
  const [command, account, extra] = argv;
  if (command === 'start') {
    console.log(await start(account));
    console.error('Open this link in a private window, sign in to ChatGPT account "' + account + '" and approve. The page then fails to load (expected). Copy the full address-bar URL.');
  } else if (command === 'finish') {
    const chunks = []; for await (const c of process.stdin) chunks.push(c);
    console.log(JSON.stringify(await finish(account, Buffer.concat(chunks).toString('utf8'))));
  } else if (command === 'serve') {
    await serve(account, extra);
  } else if (command === 'status' || command === 'check') {
    await inspect(account, command, extra);
  } else if (command === 'usage') {
    await usage(account);
  } else {
    throw new Error('Usage: headless.js start|finish|serve|status|check ACCOUNT [MODEL]; headless.js usage [ACCOUNT]');
  }
}

module.exports = {accountDir, start, finish, authorizeUrl, fileContext, lockAccount, serve, inspect, refreshFor, base};
if (require.main === module) main(process.argv.slice(2)).catch(e => { console.error(e.message); process.exitCode = 1; });
