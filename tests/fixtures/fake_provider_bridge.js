#!/usr/bin/env node
// Test fixture for tests/token_expiry.py. Not shipped, not imported by production code.
//
//   FLYWHEEL_SUBSCRIPTIONS_DIR=<temp> node tests/fixtures/fake_provider_bridge.js ACCOUNT
//
// Three stubs, and only these three:
//   1. The provider is a local fake: an HTTP server on 127.0.0.1 inside this process. global.fetch is replaced,
//      before any module is required, by a stub that sends https://auth.openai.com and https://api.openai.com to
//      that server and refuses every other origin. Nothing leaves the machine.
//   2. The tokens are synthetic: the script hands the provider the access and refresh token it "issued" through
//      FAKE_PROVIDER_ACCESS and FAKE_PROVIDER_REFRESH, and every token the provider issues later is made up here.
//   3. (The harness child is a fixture too, but it lives in tests/token_expiry.py.)
// Everything else is production code: headless.fileContext and lockAccount, chatgpt.connect, headless.refreshFor
// and bridge.listen, wired the way `headless.js serve` wires them.
//
// Protocol: stdout carries one JSON object per line. The first is {"descriptor": {port, token}}. Every provider
// request then prints {"provider": {...}} before it is answered. stdin takes one JSON command per line:
//   {"next_responses": [{"status": 429, "retry_after": 600}, ...]}   answer the next /v1/responses calls with these
//   {"sync": N}                                                       print {"ack": N}; everything before it is out
// When stdin closes the bridge stops, the descriptor is removed (bridge.stop() leaves it; see NOTES-C.md), the
// account lock is released, and the process exits 0 after printing {"stopped": {...}}.
'use strict';
const crypto = require('node:crypto');
const fsSync = require('node:fs');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const readline = require('node:readline');

const account = process.argv[2] || 'a1';
const LIFETIME = 3600;  // expires_in the provider grants; Track A measured 3600 s for a real seat (SEAT-DESIGN.md b)
const SCOPE = 'resource.invoke chatgpt.tokens.use.direct';
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');  // a pipe: synchronous on Linux

// ---- Stub 1 and 2: the fake provider and its synthetic tokens --------------------------------------------------
const initialAccess = process.env.FAKE_PROVIDER_ACCESS;
let currentRefresh = process.env.FAKE_PROVIDER_REFRESH;
if (!initialAccess || !currentRefresh) throw new Error('fixture: FAKE_PROVIDER_ACCESS and FAKE_PROVIDER_REFRESH are required');
const live = new Set([initialAccess]);  // access tokens the provider accepts
let generation = 0;
const scripted = [];                     // queued /v1/responses answers from {"next_responses": [...]}
const {privateKey, publicKey} = crypto.generateKeyPairSync('rsa', {modulusLength:2048});
const jwk = {...publicKey.export({format:'jwk'}), kid:'fixture', use:'sig', alg:'RS256'};
const synthetic = kind => 'synthetic-' + kind + '-' + generation + '-' + crypto.randomBytes(12).toString('hex');

function idToken(client, nonce) {
  const now = Math.floor(Date.now() / 1000);
  const claims = {iss:'https://auth.openai.com', aud:client, sub:'synthetic-subject', iat:now, exp:now + 600, ...(nonce && {nonce})};
  const signed = [{alg:'RS256', kid:'fixture'}, claims].map(x => Buffer.from(JSON.stringify(x)).toString('base64url')).join('.');
  return signed + '.' + crypto.sign('RSA-SHA256', Buffer.from(signed), privateKey).toString('base64url');
}

function issue(client, nonce) {
  generation++;
  const access = synthetic('access'), refresh = synthetic('refresh');
  live.add(access);
  currentRefresh = refresh;  // rotation: the refresh token just used is spent
  return {access_token:access, refresh_token:refresh, expires_in:LIFETIME, token_type:'bearer', scope:SCOPE,
    id_token:idToken(client, nonce)};
}

const provider = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const raw = Buffer.concat(chunks).toString('utf8');
  const [, host, ...rest] = req.url.split('/');
  const route = '/' + rest.join('/');
  const bearer = (req.headers.authorization || '').replace(/^Bearer /, '') || null;
  const event = {host, method:req.method, path:route};
  const json = (status, body, headers = {}) => {
    emit({provider:{...event, status}});
    res.writeHead(status, {'Content-Type':'application/json', ...headers});
    res.end(JSON.stringify(body));
  };
  if (host === 'auth.openai.com' && req.method === 'POST' && route === '/api/accounts/oauth/token') {
    const form = new URLSearchParams(raw);
    event.grant_type = form.get('grant_type');
    if (form.get('grant_type') === 'refresh_token') {
      event.refresh_token = form.get('refresh_token');
      if (form.get('refresh_token') !== currentRefresh)
        return json(400, {error:'invalid_grant', error_description:'The refresh token was already used or revoked.'});
      return json(200, issue(form.get('client_id')));
    }
    if (form.get('grant_type') === 'authorization_code' && form.get('code'))
      return json(200, issue(form.get('client_id'), form.get('nonce')));
    return json(400, {error:'unsupported_grant_type'});
  }
  if (host === 'auth.openai.com' && req.method === 'GET' && route === '/.well-known/jwks.json')
    return json(200, {keys:[jwk]});
  if (host !== 'api.openai.com') return json(404, {error:{message:'fixture: unknown host'}});
  event.bearer = bearer;
  const expired = () => json(401, {error:{message:'Your authentication token has expired. Please try signing in again.',
    type:'invalid_request_error', code:'token_expired'}});
  if (req.method === 'GET' && route === '/v1/models') {
    if (!live.has(bearer)) return expired();
    return json(200, {models:[{visibility:'list', slug:'fixture', display_name:'Fixture'}]});
  }
  if (req.method === 'POST' && route === '/v1/responses') {
    if (!live.has(bearer)) return expired();
    const next = scripted.shift();
    if (next) {
      const headers = next.retry_after === undefined ? {} : {'Retry-After':String(next.retry_after)};
      return json(next.status, {error:{message:'You have hit your ChatGPT usage limit.', type:'usage_limit_reached'}}, headers);
    }
    // The token that dies mid-flight: the access token the run started with answers one completion, then the
    // provider stops accepting it, while the client's stored expiry still says it is fresh.
    if (bearer === initialAccess) live.delete(initialAccess);
    emit({provider:{...event, status:200}});
    res.writeHead(200, {'Content-Type':'text/event-stream', 'Cache-Control':'no-store'});
    res.end('data: ' + JSON.stringify({type:'response.created', response:{id:'resp_fixture'}}) + '\n\n' +
      'data: ' + JSON.stringify({type:'response.completed', response:{output:[{type:'message',
        content:[{type:'output_text', text:'ok'}]}], usage:{input_tokens:7, output_tokens:1, total_tokens:8}}}) + '\n\n');
    return;
  }
  return json(404, {error:{message:'fixture: unknown route'}});
});

async function main() {
  await new Promise((resolve, reject) => { provider.once('error', reject); provider.listen(0, '127.0.0.1', resolve); });
  const local = 'http://127.0.0.1:' + provider.address().port;
  const native = global.fetch;
  global.fetch = async (url, options = {}) => {
    const target = new URL(String(url));
    if (!['https://auth.openai.com', 'https://api.openai.com'].includes(target.origin))
      throw new Error('fixture: refusing a request outside the fake provider: ' + target.origin);
    return native(local + '/' + target.host + target.pathname + target.search, options);
  };

  // Production modules, required only after fetch is stubbed.
  const headless = require('../../desktop/subscriptions/headless');
  const chatgpt = require('../../desktop/subscriptions/chatgpt');
  const bridge = require('../../desktop/subscriptions/bridge');

  // As `headless.js serve` does: hold the account lock for the life of the bridge, open a file-backed context,
  // connect with a sign-in that refuses (a headless seat has no browser), and listen with the refresh injected.
  const unlock = await headless.lockAccount(account);
  const ctx = headless.fileContext(account);
  await ctx.init();
  const noBrowser = async () => {
    throw Object.assign(new Error('fixture: sign-in was requested; a headless seat has no browser'), {needsLogin:true});
  };
  const {models, complete, refresh} = await chatgpt.connect(ctx, noBrowser);
  const model = models.find(m => /codex/i.test(m.id))?.id || models[0]?.id;
  const connection = await bridge.listen(ctx.dir, 'chatgpt', model, complete, account,
    () => headless.refreshFor(account, refresh));
  const descriptorFile = path.join(ctx.dir, 'chatgpt.json');
  const {port, token} = JSON.parse(await fs.readFile(descriptorFile, 'utf8'));
  emit({descriptor:{port, token, model}});

  let stopping;
  const shutdown = () => stopping ||= (async () => {
    await connection.stop();
    const descriptorAfterStop = fsSync.existsSync(descriptorFile);
    // Fixture-side cleanup: bridge.stop() does not delete the descriptor (handed over in NOTES-C.md).
    await fs.rm(descriptorFile, {force:true});
    await unlock();
    provider.close();
    provider.closeAllConnections();
    emit({stopped:{descriptor_after_stop:descriptorAfterStop, descriptor_now:fsSync.existsSync(descriptorFile)}});
  })();
  const lines = readline.createInterface({input:process.stdin});
  lines.on('line', line => {
    if (!line.trim()) return;
    const command = JSON.parse(line);
    if (Array.isArray(command.next_responses)) scripted.push(...command.next_responses);
    if (command.sync !== undefined) emit({ack:command.sync});
  });
  lines.on('close', () => { shutdown().catch(err => { console.error(err.stack); process.exitCode = 1; }); });
}

main().catch(err => { console.error('fixture: ' + (err?.stack || err)); process.exit(1); });
