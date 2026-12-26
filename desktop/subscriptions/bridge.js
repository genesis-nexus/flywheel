const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {randomUUID, randomBytes, timingSafeEqual} = require('node:crypto');

const LIMIT = 2 * 1024 * 1024;
const USAGE_LIMIT = 1024 * 1024;
// How long one completion may run. A high-effort reply reasons for minutes before the provider sends anything
// usable, and the ordinary limit cut those off mid-answer, so the wait follows the effort the caller asked for.
const COMPLETION_MS = 150000;
const HIGH_EFFORT_MS = 600000;
// The efforts that reason for minutes: all three get the long wait, because a shorter one would cut them off the
// same way it cut off high.
const LONG_EFFORTS = new Set(['high', 'xhigh', 'max']);
const USAGE_FILE = 'usage.jsonl';
const usageWrites = new Map();
const tokenCount = n => Number.isSafeInteger(n) && n >= 0 ? n : null;

function recordUsage(file, provider, account, model, status, usage) {
  // Only these fields go to disk, never the reply, error, request or headers.
  const line = JSON.stringify({ts:new Date().toISOString(), provider, account, model, status,
    prompt_tokens:tokenCount(usage?.prompt_tokens), completion_tokens:tokenCount(usage?.completion_tokens),
    total_tokens:tokenCount(usage?.total_tokens), cached_tokens:tokenCount(usage?.prompt_tokens_details?.cached_tokens)}) + '\n';
  const bytes = Buffer.byteLength(line);
  if (bytes > USAGE_LIMIT) return;
  const {O_APPEND, O_CREAT, O_WRONLY, O_NOFOLLOW, O_NONBLOCK} = fs.constants;
  const flags = O_APPEND | O_CREAT | O_WRONLY | O_NOFOLLOW | O_NONBLOCK;
  // Multiple in-flight requests (or connections in this process) share the rotation check.
  const write = (usageWrites.get(file) || Promise.resolve()).then(async () => {
    const handle = await fs.open(file, flags, 0o600);
    try {
      const info = await handle.stat();
      if (!info.isFile()) return;
      if (process.platform !== 'win32' && (info.mode & 0o777) !== 0o600) await handle.chmod(0o600);
      if (info.size + bytes <= USAGE_LIMIT) {
        await handle.appendFile(line);
        return;
      }
    } finally { await handle.close(); }
    await fs.rename(file, file + '.1');
    await fs.appendFile(file, line, {mode:0o600, flag:flags});
  }).catch(() => { /* Metering must not change the result of a subscription request. */ });
  usageWrites.set(file, write);
  return write.finally(() => { if (usageWrites.get(file) === write) usageWrites.delete(file); });
}

function messageText(value) {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  if (Array.isArray(value) && value.every(p => p.type === 'text' && typeof p.text === 'string'))
    return value.map(p => p.text).join('\n');
  throw new Error('This worker accepts text and file-tool messages');
}

function validate(body, model) {
  if (body.model !== model || !Array.isArray(body.messages) || !body.messages.length)
    throw new Error('Select the connected model');
  if (body.tools && (!Array.isArray(body.tools) || body.tools.some(t =>
    t.type !== 'function' || typeof t.function?.name !== 'string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(t.function.name))))
    throw new Error('Unsupported tool');
  for (const msg of body.messages) {
    if (!['system','developer','user','assistant','tool'].includes(msg.role)) throw new Error('Unsupported role');
    messageText(msg.content);
    if (msg.tool_calls && (!Array.isArray(msg.tool_calls) || msg.role !== 'assistant' ||
        msg.tool_calls.some(call => call.type !== 'function' || !call.id || !call.function?.name ||
          typeof call.function.arguments !== 'string'))) throw new Error('Invalid tool history');
    if (msg.role === 'tool' && !msg.tool_call_id) throw new Error('Missing tool call ID');
  }
}

// The reasoning effort a completion asks for, normalised the way the provider request is. Anything that is not
// a short string counts as unset, so a request that sends none behaves exactly as it did before.
function reasoningEffort(body) {
  const value = body?.reasoning_effort;
  if (typeof value !== 'string') return null;
  const effort = value.trim().toLowerCase();
  return effort && effort.length <= 32 ? effort : null;
}

// The wait for one completion: the long limit for the efforts that reason for minutes, the ordinary one for
// every other effort and for a request that names none.
function completionMs(body) {
  const effort = reasoningEffort(body);
  return effort && LONG_EFFORTS.has(effort) ? HIGH_EFFORT_MS : COMPLETION_MS;
}

function respond(res, model, stream, {usage, ...message}, includeUsage, effort = null) {
  const common = {id:'chatcmpl-' + randomUUID(), model, created:Math.floor(Date.now()/1000),
    ...(effort && {reasoning_effort:effort})};
  const finish = message.tool_calls?.length ? 'tool_calls' : 'stop';
  if (!stream) {
    res.writeHead(200, {'Content-Type':'application/json'});
    return res.end(JSON.stringify({...common, object:'chat.completion', ...(usage && {usage}), choices:[{index:0, message, finish_reason:finish}]}));
  }
  // Each tool call needs a stable index in the Hermes streaming protocol.
  const delta = {...message};
  if (delta.tool_calls) delta.tool_calls = delta.tool_calls.map((call,index) => ({...call,index}));
  res.writeHead(200, {'Content-Type':'text/event-stream', 'Cache-Control':'no-store'});
  for (const [part, reason] of [[delta, null], [{}, finish]]) {
    const chunk = {...common,object:'chat.completion.chunk',choices:[{index:0,delta:part,finish_reason:reason}]};
    res.write('data: ' + JSON.stringify(chunk) + '\n\n');
  }
  if (usage && includeUsage) res.write('data: ' + JSON.stringify({...common,object:'chat.completion.chunk',choices:[],usage}) + '\n\n');
  res.end('data: [DONE]\n\n');
}

// `refresh` is optional and injected: only a process that owns the account's refresh token passes one
// (headless serve). Without it the refresh route does not exist and answers 404 like any unknown route.
async function listen(directory, provider, model, complete, account = null, refresh = null) {
  await fs.mkdir(directory, {recursive:true,mode:0o700});
  const info = await fs.lstat(directory);
  if (!info.isDirectory() || (process.platform !== 'win32' && (info.uid !== process.getuid() || (info.mode & 0o077))))
    throw new Error('The desktop connection directory must be private to your OS user.');
  const token = randomBytes(32).toString('hex');
  const auth = Buffer.from('Bearer ' + token);
  const active = new Set();
  const usageFile = path.resolve(directory, USAGE_FILE);
  let finishClosing;
  const idleWaiters = new Set();
  const settled = () => {
    if (active.size) return;
    if (finishClosing) finishClosing();
    for (const done of idleWaiters) done();
    idleWaiters.clear();
  };
  const server = http.createServer(async (req, res) => {
    const completionRoute = req.method === 'POST' && req.url === '/' + provider + '/v1/chat/completions';
    let logged = false;
    const meter = async (status, usage) => {
      if (!completionRoute || logged) return;
      logged = true;
      await recordUsage(usageFile, provider, account, model, status, usage);
    };
    const reply = (status, message, extra) => {
      if (res.destroyed) return;
      res.writeHead(status, {'Content-Type':'application/json'});
      res.end(JSON.stringify({error:{message, ...extra}}));
    };
    const meteredReply = async (status, message, extra) => {
      await meter(status);
      reply(status, message, extra);
    };
    const supplied = Buffer.from(req.headers.authorization || '');
    if (req.headers.origin || supplied.length !== auth.length || !timingSafeEqual(supplied,auth))
      return meteredReply(401,'The desktop connection is private');
    if (req.method === 'GET' && req.url === '/' + provider + '/status') {
      res.writeHead(200, {'Content-Type':'application/json', 'Cache-Control':'no-store'});
      return res.end(JSON.stringify({model}));
    }
    if (typeof refresh === 'function' && req.method === 'POST' && req.url === '/' + provider + '/refresh')
      return refreshRoute(res, reply);
    if (!completionRoute) return reply(404, 'Unknown subscription route');
    if (active.size >= 4) return meteredReply(429, 'This desktop connection is busy');
    // The request body decides how long the completion may run, so it is read and checked before the wait starts.
    let body;
    try {
      let size = 0;
      const chunks = [];
      for await (const chunk of req) {
        size += chunk.length;
        if (size > LIMIT) return reply(413, 'Request is too large');
        chunks.push(chunk);
      }
      body = JSON.parse(Buffer.concat(chunks));
      validate(body, model);
    } catch { return reply(400, 'Invalid request or model does not match the active connection'); }
    const controller = new AbortController();
    active.add(controller);
    const timer = setTimeout(() => controller.abort(), completionMs(body));
    res.on('close', () => controller.abort());
    try {
      const message = await complete(body, controller.signal);
      await meter(200, message.usage);
      // The reply names the effort it was given, so a caller can see what the provider was asked for.
      if (!res.destroyed) respond(res, model, body.stream === true, message, body.stream_options?.include_usage === true, reasoningEffort(body));
    } catch (err) {
      // Pass the provider's real HTTP status through; 502 only when the error carries none.
      const status = err?.status ?? err?.response?.status;
      const code = Number.isInteger(status) && status >= 400 && status <= 599 ? status : 502;
      const kind = [err?.code, err?.name].filter(v => typeof v === 'string' && v).join('/') || 'Error';
      // The provider's own short code, when it named one. Without it a 400 reads as a sign-in or plan problem,
      // which sends the reader looking in the wrong place: an unsupported reasoning effort arrives as a plain 400.
      const providerCode = typeof err?.providerCode === 'string' && /^[a-z0-9_.-]{1,64}$/i.test(err.providerCode)
        ? err.providerCode : null;
      const named = providerCode ? ', provider code ' + providerCode : '';
      // Additive fields only: the numbers stay out of `message` and keep their own names, so older readers keep
      // working. The message gains the provider's code when there is one, and the request fields worth checking.
      const number = value => typeof value === 'number' && Number.isFinite(value) ? value : null;
      await meteredReply(code, 'Subscription request failed (provider ' + (code === status ? 'status ' + status : 'error, no status') +
        ', ' + kind + named + '). Check sign-in, selected model, reasoning effort and plan allowance.',
        {provider_status:Number.isInteger(status) ? status : null, provider_code:providerCode,
         retry_after_seconds:number(err?.retryAfterSeconds), reset_at:number(err?.resetAt)});
    } finally {
      clearTimeout(timer);
      active.delete(controller);
      settled();
    }
  });
  // Same abort discipline as a completion: one controller in `active`, a 150-second limit, and a `finally`
  // that always clears it, so a hung grant can neither outlive stop() nor hold a slot forever. The reply
  // carries the lifetime only; error replies use fixed text and never the error's own message.
  async function refreshRoute(res, reply) {
    const controller = new AbortController();
    active.add(controller);
    const timer = setTimeout(() => controller.abort(), 150000);
    res.on('close', () => controller.abort());
    try {
      const aborted = new Promise((_, reject) => controller.signal.addEventListener('abort',
        () => reject(Object.assign(new Error('Refresh aborted'), {name:'AbortError'})), {once:true}));
      const pending = Promise.resolve().then(() => refresh(controller.signal));
      pending.catch(() => {});
      const result = await Promise.race([pending, aborted]);
      const expiry = result?.expiry, expiresIn = result?.expires_in;
      if (!Number.isFinite(expiry) || !Number.isFinite(expiresIn)) throw new Error('Refresh returned no lifetime');
      if (res.destroyed) return;
      res.writeHead(200, {'Content-Type':'application/json', 'Cache-Control':'no-store'});
      res.end(JSON.stringify({refreshed:true, expiry, expires_in:expiresIn}));
    } catch (err) {
      if (err?.needsLogin === true || err?.code === 'invalid_grant')
        reply(401, 'The refresh grant was rejected. Sign in to this account again.', {code:'needs_login'});
      else reply(502, 'The subscription could not be refreshed. Try again later.', {code:'provider_error'});
    } finally {
      clearTimeout(timer);
      active.delete(controller);
      settled();
    }
  }
  await new Promise((resolve,reject) => { server.once('error',reject); server.listen(0,'127.0.0.1',resolve); });
  const filename = path.join(directory, provider + '.json');
  // A stopped bridge takes its descriptor with it, best-effort and only while the file is still its own: a run
  // that started later (a model switch listens before it stops the old one) has replaced it and keeps it.
  const forget = async () => {
    try {
      const current = JSON.parse(await fs.readFile(filename, 'utf8'));
      if (current?.token === token) await fs.rm(filename, {force:true});
    } catch {}
  };
  const stop = () => {
    for (const c of active) c.abort();
    server.close();
    server.closeAllConnections();
    const closed = active.size ? new Promise(resolve => { finishClosing = resolve; }) : Promise.resolve();
    return Promise.all([closed, forget()]).then(() => {});
  };
  // Replace the descriptor atomically. A concurrent run keeps its original
  // ephemeral port and token and cannot be switched to another session.
  const temporary = path.join(directory, randomUUID() + '.tmp');
  try {
    await fs.writeFile(temporary, JSON.stringify({port:server.address().port,token}), {mode:0o600,flag:'wx'});
    await fs.rename(temporary,filename);
  } catch (err) {
    stop();
    await fs.rm(temporary,{force:true});
    throw err;
  }
  // Resolves once no request is in flight, so a caller can let the last reply go out before stop().
  const idle = () => active.size ? new Promise(resolve => idleWaiters.add(resolve)) : Promise.resolve();
  return {stop, idle};
}
module.exports = {listen, messageText, validate, reasoningEffort, completionMs};
