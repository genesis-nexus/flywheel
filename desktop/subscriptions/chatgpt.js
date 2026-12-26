const crypto = require('node:crypto');
const http = require('node:http');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {messageText} = require('./bridge');

const issuer = 'https://auth.openai.com';
const resource = 'https://api.openai.com/v1';
const usageScope = 'chatgpt.tokens.use.direct';
const random = () => crypto.randomBytes(32).toString('base64url');

// The desktop connectors share the single-account bridge directory. Headless
// ChatGPT supplies its own account directory through the file-backed context.
const desktopProbeDir = () => path.join(os.homedir(), '.flywheel-subscriptions');
const probeEnabled = () => process.env.FLYWHEEL_PROBE_HEADERS !== '0';
const probeWrites = new Map();
const probeSamples = new Map();
const probeFile = directory => path.resolve(directory, 'header-names.json');
const probeKeys = ['/models', '/models:429', '/responses', '/responses:429', 'copilot-cli', 'copilot'];

function namesEntry(names, status) {
  const entry = {status, names};
  if (status === 429) Object.assign(entry, {
    retryAfter:names.includes('retry-after'),
    rateLimit:names.some(name => name.includes('ratelimit')),
    reset:names.some(name => name.includes('reset')),
    limit:names.some(name => name.includes('limit'))
  });
  return entry;
}

async function readProbe(file) {
  try {
    if (!(await fs.lstat(file)).isFile()) return {};
    const previous = JSON.parse(await fs.readFile(file, 'utf8'));
    return Object.fromEntries(probeKeys.flatMap(key => {
      const {status, names} = previous?.[key] || {};
      return (status === null || Number.isInteger(status)) && Array.isArray(names) && names.every(name => typeof name === 'string')
        ? [[key, namesEntry(names, status)]] : [];
    }));
  } catch { return {}; }
}

async function recordNames(directory, key, getNames, status = null) {
  if (!probeEnabled()) return;
  const file = probeFile(directory);
  const sample = file + '\0' + key;
  if (probeSamples.has(sample)) return;
  const names = [...new Set(getNames())].sort();
  probeSamples.set(sample, status);
  const entry = namesEntry(names, status);

  // Serialize read/merge/replace for concurrent replies in this bridge process.
  const pending = (probeWrites.get(file) || Promise.resolve()).then(async () => {
    let tmp;
    try {
      await fs.mkdir(path.dirname(file), {recursive:true, mode:0o700});
      const info = await fs.lstat(path.dirname(file));
      if (!info.isDirectory() || (process.platform !== 'win32' && (info.uid !== process.getuid() || (info.mode & 0o077)))) {
        probeSamples.delete(sample);
        return;
      }
      // Keep the other endpoint/provider samples while replacing this one.
      const previous = await readProbe(file);
      // The first reply after a restart replaces the old sample and its 429 companion.
      if (key === '/models' || key === '/responses') delete previous[key + ':429'];
      tmp = file + '.' + crypto.randomUUID() + '.tmp';
      await fs.writeFile(tmp, JSON.stringify({...previous, [key]:entry}, null, 2) + '\n', {mode:0o600, flag:'wx'});
      await fs.rename(tmp, file);
    } catch {
      probeSamples.delete(sample);
      if (tmp) await fs.rm(tmp, {force:true}).catch(() => {});
    }
  });
  probeWrites.set(file, pending);
  await pending;
  if (probeWrites.get(file) === pending) probeWrites.delete(file);
}

async function request(url, options = {}, probeDir) {
  const response = await fetch(url, {signal:AbortSignal.timeout(30000), ...options, redirect:'error'});
  const endpoint = url === resource + '/models' ? '/models' : url === resource + '/responses' ? '/responses' : null;
  if (probeEnabled() && probeDir && endpoint) {
    try {
      // Sample the first reply, plus the first 429 if the first reply wasn't one.
      const firstStatus = probeSamples.get(probeFile(probeDir) + '\0' + endpoint);
      if (firstStatus === undefined || (firstStatus !== 429 && response.status === 429)) {
        const key = firstStatus === undefined ? endpoint : endpoint + ':429';
        await recordNames(probeDir, key, () => Array.from(response.headers.keys(), name => name.toLowerCase()), response.status);
      }
    } catch { /* A probe failure must not change the provider response. */ }
  }
  if (!response.ok) throw Object.assign(new Error('OpenAI declined the request (' + response.status + ').'),
    {status:response.status, ...await rejection(response)});
  return response;
}

const finite = value => typeof value === 'number' ? (Number.isFinite(value) ? value : null)
  : typeof value === 'string' && value.trim() && Number.isFinite(Number(value)) ? Number(value) : null;

// The reset window and the provider's error code from a rejected reply, read from a clone so the
// original body stays intact. Only numbers and a short code leave here, never the body text.
async function rejection(response) {
  let retryAfterSeconds = null, resetAt = null, providerCode = null;
  const header = response.headers.get('retry-after');
  if (header !== null) {
    const seconds = finite(header);
    const date = seconds === null ? Date.parse(header) : NaN;
    retryAfterSeconds = seconds !== null && seconds >= 0 ? seconds
      : Number.isFinite(date) ? Math.max(0, Math.ceil((date - Date.now()) / 1000)) : null;
  }
  try {
    const text = await Promise.race([response.clone().text(),
      new Promise((_, reject) => setTimeout(reject, 2000).unref())]);
    if (text.length <= 65536) {
      const body = JSON.parse(text);
      const error = body?.error && typeof body.error === 'object' ? body.error : body;
      const at = finite(error?.resets_at), inSeconds = finite(error?.resets_in_seconds);
      if (at !== null && at > 0) resetAt = at > 1e12 ? at / 1000 : at;
      else if (inSeconds !== null && inSeconds >= 0) resetAt = Date.now() / 1000 + inSeconds;
      const code = typeof body?.error === 'string' ? body.error : error?.code ?? error?.type;
      if (typeof code === 'string' && /^[a-z0-9_.-]{1,64}$/i.test(code)) providerCode = code;
    }
  } catch { /* A body that is not JSON carries no window. */ }
  return {retryAfterSeconds, resetAt, providerCode};
}

function identity(token, keys, client, nonce) {
  if (typeof token !== 'string' || token.length > 65536) throw new Error('Invalid OpenAI identity');
  const parts = token.split('.');
  if (parts.length !== 3) throw new Error('Invalid OpenAI identity');
  const [header, claims] = parts.slice(0,2).map(s => JSON.parse(Buffer.from(s, 'base64url')));
  const matching = keys.filter(k => k.kid === header.kid && k.kty === 'RSA' && (!k.use || k.use === 'sig') &&
    (!k.alg || k.alg === 'RS256') && (!k.key_ops || k.key_ops.includes('verify')));
  if (!header.kid || header.alg !== 'RS256' || header.crit || matching.length !== 1 ||
      !crypto.verify('RSA-SHA256', Buffer.from(parts[0] + '.' + parts[1]),
        crypto.createPublicKey({key:matching[0], format:'jwk'}), Buffer.from(parts[2],'base64url')))
    throw new Error('Invalid OpenAI signature');
  const now = Date.now() / 1000;
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== issuer || !aud.includes(client) || ((aud.length > 1 || claims.azp) && claims.azp !== client) ||
      !Number.isFinite(claims.exp) || claims.exp <= now || !Number.isFinite(claims.iat) || claims.iat > now + 5 ||
      (claims.nbf !== undefined && (!Number.isFinite(claims.nbf) || claims.nbf > now + 5)) ||
      claims.nonce !== nonce || typeof claims.sub !== 'string' || !claims.sub)
    throw new Error('Invalid OpenAI identity claims');
  return claims.sub;
}

async function grant(params) {
  return (await request(issuer + '/api/accounts/oauth/token', {method:'POST',
    body:new URLSearchParams({...params, resource})})).json();
}

function credential(data, previous = {}) {
  const scope = data.scope ?? previous.scope ?? '';
  if (!scope.split(' ').includes(usageScope) || !scope.split(' ').includes('resource.invoke') ||
      !data.access_token || data.token_type?.toLowerCase() !== 'bearer' ||
      !Number.isFinite(data.expires_in) || data.expires_in <= 0)
    throw new Error('ChatGPT plan usage was not granted. Reconnect and choose an eligible account.');
  return {...previous, scope, access:data.access_token, refresh:data.refresh_token || previous.refresh,
    expiry:Date.now() + data.expires_in * 1000};
}

async function signIn(ctx, openBrowser, existing) {
  let host = ctx.globalState.get('chatgptHost');
  if (!host) {
    host = 'urn:uuid:' + crypto.randomUUID();
    await ctx.globalState.update('chatgptHost', host);
  }
  const state = random(), nonce = random(), verifier = random();
  let done;
  const result = new Promise(resolve => { done = resolve; });
  const server = http.createServer((req,res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (req.method !== 'GET' || url.pathname !== '/auth/callback' || url.searchParams.get('state') !== state) {
      res.writeHead(400); return res.end('Invalid sign-in request.');
    }
    res.writeHead(200, {'Content-Type':'text/plain', 'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'});
    res.end('Return to Flywheel in VS Code to check the connection.');
    done(url.searchParams);
  });
  await new Promise((resolve,reject) => { server.once('error',reject); server.listen(0,'127.0.0.1',resolve); });
  const redirect = 'http://127.0.0.1:' + server.address().port + '/auth/callback';
  const timer = setTimeout(() => done(null), 180000);
  try {
    const priorClient = ctx.globalState.get('chatgptRegistration');
    const params = new URLSearchParams({client_id:priorClient || 'dynamic_agent_client',
      ext_agent_host_id:host, response_type:'code', redirect_uri:redirect,
      scope:'openid profile email offline_access resource.invoke ' + usageScope, resource, state, nonce,
      code_challenge_method:'S256', code_challenge:crypto.createHash('sha256').update(verifier).digest('base64url')});
    if (!priorClient) params.set('agent_name_hint','Flywheel');
    if (priorClient && existing?.id && priorClient === existing.client) params.set('id_token_hint',existing.id);
    if (!await openBrowser(issuer + '/api/accounts/authorize?' + params)) throw new Error('Could not open ChatGPT sign-in.');
    const callback = await result;
    if (!callback || callback.has('error') || !callback.get('code')) throw new Error('ChatGPT sign-in expired or was declined.');
    const client = callback.get('client_id') || priorClient;
    if (!client || client === 'dynamic_agent_client' || (priorClient && client !== priorClient))
      throw new Error('ChatGPT returned a different registration.');
    await ctx.globalState.update('chatgptRegistration', client);
    const data = await grant({grant_type:'authorization_code', client_id:client,
      code:callback.get('code'), code_verifier:verifier, redirect_uri:redirect});
    const jwks = await (await request(issuer + '/.well-known/jwks.json')).json();
    const subject = identity(data.id_token, jwks.keys, client, nonce);
    if (existing?.client === client && existing.subject !== subject) throw new Error('ChatGPT account changed.');
    const saved = {...credential(data), client, subject, id:data.id_token};
    await ctx.secrets.store('chatgpt', JSON.stringify(saved));
    return saved;
  } finally {
    clearTimeout(timer); server.close(); server.closeAllConnections();
  }
}

function responsesInput(body) {
  const input = [];
  const instructions = [];
  const tools = (body.tools || []).map(({function:f}) => ({type:'function', name:f.name,
    description:f.description || f.name, parameters:f.parameters || {type:'object'}, strict:false}));
  if (tools.length) input.push({type:'additional_tools', role:'developer', tools});
  for (const m of body.messages) {
    const content = messageText(m.content);
    if (m.role === 'system' || m.role === 'developer') instructions.push(content);
    else if (m.role === 'tool') input.push({type:'function_call_output',call_id:m.tool_call_id,output:content});
    else {
      if (content) input.push({role:m.role,content});
      for (const call of m.tool_calls || []) input.push({type:'function_call',call_id:call.id,
        name:call.function.name, arguments:call.function.arguments});
    }
  }
  const request = {model:body.model, store:false, stream:true, instructions:instructions.join('\n\n'), input};
  // A caller that asks for a reasoning effort gets it forwarded to the endpoint that takes one. Every other
  // request is built exactly as before, with no field added, so existing callers behave as they do today.
  const effort = reasoningEffort(body);
  if (effort) request.reasoning = {effort};
  // A caller that asks for a JSON schema gets it forwarded the same way, whether or not the request carries
  // tools: the endpoint accepts a reasoning effort, a schema and tools together, which is what a coding
  // client sends. Anything without a schema object is treated as unset rather than forwarded.
  const format = responseFormat(body);
  if (format) request.text = {format};
  return request;
}

// The chat-completions response_format, normalised for the responses endpoint. Both a name and a schema
// object are required: the endpoint refuses a nameless schema with a 400, and a caller that sends one is
// better served by the request going out as before than by it failing on a field it did not set properly.
// Absent, empty, whitespace-only or wrongly typed values are treated as unset, like every other optional
// field here.
function responseFormat(body) {
  const wanted = body?.response_format?.json_schema;
  if (!wanted || typeof wanted !== 'object') return null;
  const name = typeof wanted.name === 'string' ? wanted.name.trim() : '';
  if (!name) return null;
  if (!wanted.schema || typeof wanted.schema !== 'object' || Array.isArray(wanted.schema)) return null;
  const format = {type:'json_schema', name, schema:wanted.schema};
  if (wanted.strict === true) format.strict = true;
  return format;
}

// The chat-completions field a client sends, normalised for the responses endpoint. Absent, empty or
// non-string values are treated as unset rather than forwarded.
function reasoningEffort(body) {
  const value = body?.reasoning_effort;
  if (typeof value !== 'string') return null;
  const effort = value.trim().toLowerCase();
  return effort && effort.length <= 32 ? effort : null;
}

// Plan limits can arrive as events after the response has opened with HTTP 200.
const planLimitStatuses = new Map([
  ['subscription_sharing_usage_limit_exceeded', 429],
  ['subscription_sharing_usage_unavailable', 503],
  ['subscription_sharing_user_unavailable', 503]
]);

async function completed(body) {
  let tail = '';
  const decoder = new TextDecoder();
  for await (const bytes of body) {
    tail += decoder.decode(bytes, {stream:true});
    if (tail.length > 8 * 1024 * 1024) throw new Error('Provider response exceeded limit');
    let newline;
    while ((newline = tail.indexOf('\n')) !== -1) {
      const line = tail.slice(0, newline).trimEnd();
      tail = tail.slice(newline + 1);
      if (!line.startsWith('data:')) continue;
      const payload = line.slice(5).trim();
      if (payload === '[DONE]') break;
      const event = JSON.parse(payload);
      if (['response.failed','response.incomplete','error'].includes(event.type)) {
        const code = event.response?.error?.code ?? event.error?.code ?? event.code;
        const status = planLimitStatuses.get(code);
        const error = new Error('Inference failed');
        if (status !== undefined) error.status = status;
        throw error;
      }
      if (event.type !== 'response.completed') continue;
      const content = [], calls = [];
      for (const item of event.response.output) {
        if (item.type === 'message')
          for (const part of item.content) if (part.type === 'output_text' || part.type === 'refusal') content.push(part.text || part.refusal);
        if (item.type === 'function_call') calls.push({id:item.call_id, type:'function',
          function:{name:item.name, arguments:item.arguments}});
      }
      if (!content.length && !calls.length) throw new Error('Empty ChatGPT response');
      const u = event.response.usage;
      const usage = u && {prompt_tokens:u.input_tokens, completion_tokens:u.output_tokens, total_tokens:u.total_tokens,
        prompt_tokens_details:u.input_tokens_details, completion_tokens_details:u.output_tokens_details};
      return {role:'assistant', content:content.join('') || null, ...(calls.length && {tool_calls:calls}), ...(usage && {usage})};
    }
  }
  throw new Error('ChatGPT stream ended before completion');
}

async function connect(ctx, openBrowser) {
  let saved = JSON.parse(await ctx.secrets.get('chatgpt') || 'null');
  if (!saved || (saved.expiry <= Date.now() && !saved.refresh)) saved = await signIn(ctx, openBrowser, saved);
  // One refresh_token grant at a time, shared by the expiry check, a forced refresh and a 401 retry:
  // refresh tokens rotate, so a second concurrent grant would spend the token the first one just stored.
  let refreshing;
  function renew() {
    if (!refreshing) refreshing = (async () => {
      let data, updated;
      try { data = await grant({grant_type:'refresh_token', client_id:saved.client, refresh_token:saved.refresh}); }
      catch (err) {
        // The token endpoint refused the grant itself (invalid_grant and friends): only a new sign-in helps.
        if ([400,401,403].includes(err?.status)) err.needsLogin = true;
        throw err;
      }
      // A grant without the plan scope has already spent the old refresh token, so this seat needs a sign-in too.
      try { updated = credential(data,saved); } catch (err) { err.needsLogin = true; throw err; }
      await ctx.secrets.store('chatgpt', JSON.stringify(updated));
      saved = updated;
      return {expiry:saved.expiry, expires_in:data.expires_in};
    })().finally(() => { refreshing = undefined; });
    return refreshing;
  }
  async function token() {
    if (saved.expiry > Date.now() + 30000) return saved.access;
    await renew();
    return saved.access;
  }
  // Forces a grant whatever the clock says. Resolves the lifetime only, never a token.
  async function refresh() {
    const {expiry, expires_in} = await renew();
    return {expiry, expires_in};
  }
  const headers = async () => ({Authorization:'Bearer ' + await token()});
  const probeDir = probeEnabled() ? (ctx.dir || desktopProbeDir()) : undefined;
  async function models() {
    const res = await request(resource + '/models', {headers:await headers()}, probeDir);
    return (await res.json()).models.filter(m => m.visibility === 'list').map(m => ({label:m.display_name, id:m.slug}));
  }
  let catalog;
  try { catalog = await models(); }
  catch (err) {
    if (![400,401,403].includes(err.status)) throw err;
    // Try one refresh first; only when that also fails does this need a person to sign in. An error that
    // already came from a rejected grant (needsLogin) has had its refresh: do not spend a second one.
    if (saved.refresh && !err.needsLogin) {
      try {
        await refresh();
        catalog = await models();
      } catch { /* Fall through to the sign-in, exactly as before this retry existed. */ }
    }
    if (!catalog) {
      saved = await signIn(ctx, openBrowser, saved);
      catalog = await models();
    }
  }
  return {models:catalog, complete:async (body,signal) => {
    const payload = JSON.stringify(responsesInput(body));
    let used;
    const send = async () => {
      used = await token();
      return request(resource + '/responses', {method:'POST',
        headers:{Authorization:'Bearer ' + used, 'Content-Type':'application/json'}, signal, body:payload}, probeDir);
    };
    let res;
    try { res = await send(); }
    catch (err) {
      // The provider rejected a token the clock still calls fresh: refresh once, repeat once, then give up.
      // Never sign in here; on a headless box that is the failure, not the fix.
      if (err?.status !== 401 || !saved.refresh) throw err;
      // If another request already rotated the token this one was sent with, reuse that grant rather than
      // spending a second one; a grant still in flight is joined through the single-flight promise.
      if (saved.access === used) await refresh();
      res = await send();
    }
    return completed(res.body);
  }, refresh};
}
module.exports = {connect, identity, responsesInput, responseFormat, completed, credential, grant, request, issuer, resource, usageScope,
  desktopProbeDir, probeEnabled, recordNames};
