const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const {listen, limitFor} = require('../desktop/subscriptions/bridge');
const {connect, completed, identity, credential, responsesInput} = require('../desktop/subscriptions/chatgpt');
const {copilotComplete} = require('../desktop/subscriptions/copilot');

const tool = {type:'function',function:{name:'read_file',description:'Read file',parameters:{type:'object'}}};
const call = {id:'call_1',type:'function',function:{name:'read_file',arguments:'{"path":"x"}'}};
const body = {model:'fixture',messages:[{role:'system',content:'You are Hermes'},{role:'user',content:'Read x'},
  {role:'assistant',content:null,tool_calls:[call]},{role:'tool',tool_call_id:'call_1',content:'value'}],tools:[tool]};

test('a reasoning effort is forwarded only when the request asks for one', () => {
  const messages = [{role:'user',content:'hi'}];
  const plain = responsesInput({model:'fixture',messages});
  assert.equal('reasoning' in plain, false);
  assert.deepEqual({...plain}, {model:'fixture',store:false,stream:true,instructions:'',input:[{role:'user',content:'hi'}]});

  const asked = responsesInput({model:'fixture',messages,reasoning_effort:'  HIGH '});
  assert.deepEqual(asked.reasoning, {effort:'high'});
  const {reasoning,...rest} = asked;
  assert.deepEqual(rest, plain);

  for (const value of [undefined, null, '', '   ', 42, {}, [], 'none', 'minimal', 'banana']) {
    const body = responsesInput({model:'fixture',messages,reasoning_effort:value});
    assert.equal('reasoning' in body, false, 'reasoning forwarded for ' + JSON.stringify(value));
  }
});

test('a JSON schema is forwarded whether or not the request carries tools', () => {
  const schema = {type:'object',properties:{a:{type:'string'}},required:['a'],additionalProperties:false};
  const messages = [{role:'user',content:'hi'}];
  assert.equal('text' in responsesInput({model:'fixture',messages}), false);

  for (const tools of [undefined,[tool]]) {
    const asked = responsesInput({model:'fixture',messages,tools,
      response_format:{type:'json_schema',json_schema:{name:'answer',strict:true,schema}}});
    assert.deepEqual(asked.text, {format:{type:'json_schema',schema,name:'answer',strict:true}});
  }

  for (const value of [undefined,null,{}, {type:'json_schema'}, {json_schema:{name:'x'}},
    {json_schema:{name:'x',schema:'not-an-object'}}, {json_schema:{name:'x',schema:[]}},
    {json_schema:{schema}}, {json_schema:{name:'   ',schema}}, {json_schema:{name:42,schema}}]) {
    const asked = responsesInput({model:'fixture',messages,response_format:value});
    assert.equal('text' in asked, false, 'text forwarded for ' + JSON.stringify(value));
  }
});

test('CLI model selection accepts bare Copilot IDs with optional provider metadata', async () => {
  const {selectModel} = await import('../desktop/copilot-cli/models.mjs');
  const catalog = [
    {id:'untagged'},
    {id:'blocked', policy:{state:'disabled'}},
    {id:'custom/other'},
    {id:'enterprise', provider:{kind:'loki'}}
  ];
  assert.equal(await selectModel(catalog), 'untagged');
  catalog.push({id:'tagged', provider:{kind:'copilot'}});
  assert.equal(await selectModel(catalog, 'tagged'), 'tagged');
  assert.equal(await selectModel(catalog, 'untagged'), 'untagged');
  for (const id of ['blocked', 'custom/other', 'enterprise']) {
    await assert.rejects(selectModel(catalog, id), /unavailable.*untagged, tagged$/);
  }
  await assert.rejects(selectModel([]), /empty model catalog.*\/model/);
  await assert.rejects(selectModel([{id:'custom/other'}]), /other providers/);
  await assert.rejects(selectModel([{id:'blocked', policy:{state:'disabled'}}]), /disabled by policy/);
});

test('CLI offers Fusion Standard from enabled Copilot routing tiers', async () => {
  const {selectModel} = await import('../desktop/copilot-cli/models.mjs');
  const models = [{id:'auto', provider:{kind:'copilot', id:'gh'}}];
  const auto = {providerId:'gh', tiers:[{fusionTier:'standard', status:{enabled:true}}]};
  assert.equal(await selectModel(models, 'fusion', auto), 'fusion');
  assert.equal(await selectModel([], undefined, auto), 'fusion');
  assert.equal(await selectModel(models, 'fusion'), 'fusion');
  assert.equal(await selectModel([{id:'fusion'}], 'fusion'), 'fusion');
  await assert.rejects(selectModel(models, 'fusion', {...auto, providerId:'other'}), /Fusion Standard is unavailable/);
  await assert.rejects(selectModel([{...models[0], policy:{state:'disabled'}}], 'fusion', auto), /unavailable/);
  auto.tiers[0].status.enabled = false;
  await assert.rejects(selectModel(models, 'fusion', auto), /Fusion Standard is unavailable/);
  assert.equal(await selectModel(models, undefined, auto), 'auto');
});

test('Fusion requests Standard and validates Hermes tool calls from an unformatted turn', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-fusion-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  const {complete} = await import('../desktop/copilot-cli/completion.mjs');
  let content = JSON.stringify({content:'',calls:[call.function]});
  const client = {
    async createSession(config) {
      assert.equal(config.model, 'fusion');
      assert.equal(config.github.capi.fusionTier, 'standard');
      assert.deepEqual(config.tools.availableTools, []);
      assert.match(config.systemMessage.content, /Return only a JSON object/);
      return {sessionId:'test', disconnect:async()=>{}, async sendAndWait(options) {
        assert.equal(options.responseSchema, undefined);
        return {data:{content}};
      }};
    },
    deleteSession:async()=>{}
  };
  const run = () => complete(client, 'fusion', '/tmp', body, new AbortController().signal, dir);
  assert.deepEqual((await run()).tool_calls[0].function, call.function);
  content = JSON.stringify({content:'done',calls:[]});
  assert.equal((await run()).content, 'done');
  content = JSON.stringify({content:'',calls:[{name:'other',arguments:'{}'}]});
  await assert.rejects(run(), /Unknown tool/);
});

test('CLI completions return tool calls to Hermes with host tools disabled', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-cli-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  const {complete} = await import('../desktop/copilot-cli/completion.mjs');
  const closed = [];
  let name = 'read_file';
  const client = {
    async createSession(config) {
      assert.equal(config.model, 'fixture');
      assert.deepEqual(config.tools.availableTools, []);
      assert.deepEqual(config.policy.allowedModels, ['fixture']);
      assert.match(config.systemMessage.content, /You are Hermes/);
      let listener;
      return {sessionId:'test', disconnect:async()=>closed.push('disconnect'),
        on(handler) { listener = handler; return () => { listener = undefined; }; },
        async sendAndWait(options) {
          const prompt = JSON.parse(options.prompt);
          assert.deepEqual(prompt.messages, body.messages.slice(1));
          assert.deepEqual(prompt.tools, [tool.function]);
          listener?.({type:'assistant.usage',data:{inputTokens:123, quotaSnapshots:{premium:'private-quota'}}});
          return {data:{content:JSON.stringify({content:'',calls:[{name, arguments:'{"path":"x"}'}]})}};
        }};
    },
    deleteSession:async id=>closed.push(id)
  };
  const run = () => complete(client,'fixture','/tmp',body,new AbortController().signal,dir);
  assert.deepEqual((await run()).tool_calls[0].function,call.function);
  if (process.env.FLYWHEEL_PROBE_HEADERS !== '0') {
    assert.deepEqual(JSON.parse(await fs.readFile(path.join(dir, 'header-names.json'), 'utf8')), {
      'copilot-cli':{status:null, names:['inputTokens','quotaSnapshots','quotaSnapshots.premium']}
    });
  } else {
    assert.deepEqual(await fs.readdir(dir), []);
  }
  name = 'shell';
  await assert.rejects(run(),/Unknown tool/);
  assert.deepEqual(closed,['disconnect','test','disconnect','test']);
});

test('ChatGPT replays Hermes instructions, function calls, and tool results using public Responses', async () => {
  const input = responsesInput({...body,temperature:1});
  assert.deepEqual(input.input[0], {type:'additional_tools',role:'developer',tools:[{...tool.function,type:'function',strict:false}]});
  assert.equal(input.instructions,'You are Hermes');
  assert.equal(input.input[2].name,'read_file');
  assert.deepEqual(input.input.at(-1),{type:'function_call_output',call_id:'call_1',output:'value'});
  assert.equal(input.store,false);
  assert.equal(input.temperature,undefined);
  const frame = 'data: '+JSON.stringify({type:'response.completed',response:{output:[
    {type:'function_call',call_id:call.id,...call.function}]}})+'\r\n\r\n';
  assert.deepEqual((await completed([Buffer.from(frame.slice(0,7)),Buffer.from(frame.slice(7))])).tool_calls,[call]);
  await assert.rejects(completed([Buffer.from('data: [DONE]\n\n')]),/before completion/);
});

test('a reply says which reasoning effort was used, and deep efforts get longer', async () => {
  const frame = reasoning => [Buffer.from('data: ' + JSON.stringify({type:'response.completed', response:{reasoning,
    output:[{type:'message', content:[{type:'output_text', text:'ok'}]}]}}) + '\n\n')];
  assert.equal((await completed(frame({effort:'high'}))).effort, 'high');
  assert.equal('effort' in await completed(frame(undefined)), false);
  assert.equal(limitFor({}), limitFor({reasoning_effort:'medium'}));
  assert.ok(limitFor({reasoning_effort:'high'}) > limitFor({reasoning_effort:'medium'}));

  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-effort-'));
  const connection = await listen(dir, 'chatgpt', 'fixture', async asked => ({role:'assistant', content:'ok', effort:asked.reasoning_effort}));
  try {
    const {port, token} = JSON.parse(await fs.readFile(path.join(dir, 'chatgpt.json'), 'utf8'));
    const reply = await (await fetch('http://127.0.0.1:' + port + '/chatgpt/v1/chat/completions', {method:'POST',
      headers:{Authorization:'Bearer ' + token}, body:JSON.stringify({model:'fixture', messages:[{role:'user', content:'hi'}], reasoning_effort:'high'})})).json();
    assert.equal(reply.reasoning_effort, 'high');
    assert.deepEqual(reply.choices[0].message, {role:'assistant', content:'ok'});
  } finally { await connection.stop(); }
});

test('ChatGPT stream failures carry HTTP statuses only for known plan-limit codes', async () => {
  const fail = event => completed([Buffer.from('data: ' + JSON.stringify(event) + '\n\n')]);
  const failed = code => ({type:'response.failed', response:{error:{code}}});
  await assert.rejects(fail(failed('subscription_sharing_usage_limit_exceeded')), {status:429});
  await assert.rejects(fail(failed('subscription_sharing_usage_unavailable')), {status:503});
  await assert.rejects(fail(failed('subscription_sharing_user_unavailable')), {status:503});
  await assert.rejects(fail(failed('unknown_failure')), err => {
    assert.equal(err.message, 'Inference failed');
    assert.equal('status' in err, false);
    return true;
  });
  await assert.rejects(fail({type:'response.incomplete', error:{code:'subscription_sharing_usage_unavailable'}}),
    {status:503});
  await assert.rejects(fail({type:'error', code:'subscription_sharing_usage_limit_exceeded'}), {status:429});
});

test('ChatGPT probes only response header names and can be disabled', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-header-names-'));
  const file = path.join(dir, 'header-names.json');
  const disabledDir = path.join(dir, 'disabled');
  const native = global.fetch, prior = process.env.FLYWHEEL_PROBE_HEADERS;
  const secret = 'Bearer synthetic-probe-credential';
  const ctx = {dir, secrets:{get:async () => JSON.stringify({access:secret.slice(7), expiry:Date.now()+60000})}};
  const frame = 'data: '+JSON.stringify({type:'response.completed',response:{output:[
    {type:'message',content:[{type:'output_text',text:'private-response-text'}]}]}})+'\n\n';
  let limited = false, retryHeaders = true, traceHeader = 'X-Trace';
  global.fetch = async (url, options) => {
    assert.equal(options.headers.Authorization, secret);
    if (url.endsWith('/models')) {
      const response = new Response('{"models":[]}', {headers:{
        'X-Z':'header-value-marker', 'X-A':secret, 'Content-Type':'application/json'}});
      response.headers.keys = function* () { yield* ['X-Z', 'X-A', 'Content-Type']; };
      return response;
    }
    if (limited) return new Response('private-error-text', {status:429, headers:retryHeaders ? {
      'X-RateLimit-Reset':'123456789', 'Retry-After':'777', 'Content-Type':'text/plain'} : {'Content-Type':'text/plain'}});
    return new Response(frame, {headers:{[traceHeader]:'header-value-marker', 'Content-Type':'text/event-stream'}});
  };
  try {
    delete process.env.FLYWHEEL_PROBE_HEADERS;
    const run = connection => connection.complete(body, new AbortController().signal);
    const connection = await connect(ctx);
    assert.equal((await run(connection)).content, 'private-response-text');
    limited = true;
    await assert.rejects(run(connection), {status:429, message:'OpenAI declined the request (429).'});
    const recorded = await fs.readFile(file, 'utf8');
    assert.doesNotMatch(recorded, /header-value-marker|Bearer synthetic-probe-credential|private-(response|error)-text|123456789|777/);
    assert.deepEqual(JSON.parse(recorded), {
      '/models':{status:200, names:['content-type','x-a','x-z']},
      '/responses':{status:200, names:['content-type','x-trace']},
      '/responses:429':{status:429, names:['content-type','retry-after','x-ratelimit-reset'],
        retryAfter:true, rateLimit:true, reset:true, limit:true}
    });
    retryHeaders = false;
    await assert.rejects(run(connection), {status:429});
    limited = false;
    traceHeader = 'X-Later';
    await run(connection);
    assert.equal(await fs.readFile(file, 'utf8'), recorded);

    process.env.FLYWHEEL_PROBE_HEADERS = '0';
    limited = true;
    const disabled = await connect({...ctx,dir:disabledDir});
    await assert.rejects(run(disabled), {status:429});
    limited = false;
    assert.equal((await run(disabled)).content, 'private-response-text');
    await assert.rejects(fs.stat(disabledDir), {code:'ENOENT'});
  } finally {
    global.fetch = native;
    if (prior === undefined) delete process.env.FLYWHEEL_PROBE_HEADERS;
    else process.env.FLYWHEEL_PROBE_HEADERS = prior;
    await fs.rm(dir, {recursive:true, force:true});
  }
});

test('ChatGPT usage reaches regular and opted-in streaming completions', async () => {
  const raw={input_tokens:12,output_tokens:3,total_tokens:15,input_tokens_details:{cached_tokens:4},
    output_tokens_details:{reasoning_tokens:1}};
  const frame='data: '+JSON.stringify({type:'response.completed',response:{usage:raw,output:[
    {type:'message',content:[{type:'output_text',text:'ok'}]}]}})+'\n\n';
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'fw-usage-'));
  let server;
  try {
    server=await listen(dir,'chatgpt','fixture',()=>completed([Buffer.from(frame)]));
    const {token,port}=JSON.parse(await fs.readFile(path.join(dir,'chatgpt.json')));
    const post=extra=>fetch('http://127.0.0.1:'+port+'/chatgpt/v1/chat/completions',{method:'POST',
      headers:{Authorization:'Bearer '+token},body:JSON.stringify({...body,...extra})});
    const regular=await (await post({})).json();
    assert.equal(regular.usage.total_tokens,15);
    assert.equal(regular.usage.prompt_tokens_details.cached_tokens,4);
    assert.equal(regular.choices[0].message.usage,undefined);
    const sse=await (await post({stream:true,stream_options:{include_usage:true}})).text();
    const chunks=sse.split('\n').filter(l=>l.startsWith('data: {')).map(l=>JSON.parse(l.slice(6)));
    assert.deepEqual(chunks.at(-1).choices,[]);
    assert.deepEqual(chunks.at(-1).usage,regular.usage);
    assert.doesNotMatch(await (await post({stream:true})).text(),/"usage":/);
  } finally {await server?.stop();await fs.rm(dir,{recursive:true,force:true});}
});

test('subscription usage logs and reports only metering fields, with one private rotation', async () => {
  const {execFileSync} = require('node:child_process');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-meter-'));
  const report = (...args) => execFileSync(process.execPath, [require.resolve('../desktop/subscriptions/headless'), 'usage', ...args],
    {env:{...process.env, FLYWHEEL_SUBSCRIPTIONS_DIR:root}, encoding:'utf8'});
  const dir = path.join(root, 'accounts', 'a1');
  const file = path.join(dir, 'usage.jsonl');
  const fake = 'fake-credential-never-in-usage';
  let server;
  async function postTo(directory, provider, extra) {
    const {token, port} = JSON.parse(await fs.readFile(path.join(directory, provider + '.json')));
    return fetch('http://127.0.0.1:' + port + '/' + provider + '/v1/chat/completions', {method:'POST',
      headers:{Authorization:'Bearer ' + token, 'X-Fixture':fake},
      body:JSON.stringify({...body, messages:[{role:'user',content:fake}], ...extra})});
  }
  try {
    assert.equal(report(), '');
    assert.equal(JSON.parse(report('a1')).all_time.requests, 0);
    await fs.mkdir(dir, {recursive:true, mode:0o700});
    // An invalid credential file and a live lock would break any sign-in/refresh path.
    await fs.writeFile(path.join(dir, 'credential.json'), fake, {mode:0o600});
    await fs.writeFile(path.join(dir, 'serve.lock'), String(process.pid), {mode:0o600});
    const empty = report();
    assert.ok(!empty.includes(fake), 'credential leaked with no usage logs');
    assert.equal(JSON.parse(empty).all_time.requests, 0);
    const counts = {prompt_tokens:12, completion_tokens:3, total_tokens:15, cached_tokens:4};
    const unknown = Object.fromEntries(Object.keys(counts).map(key => [key, null]));
    let status;
    server = await listen(dir, 'chatgpt', 'fixture', async () => {
      if (status) throw Object.assign(new Error(fake), {status});
      return {role:'assistant', content:fake, usage:{...counts, prompt_tokens_details:{cached_tokens:4}, credential:fake}};
    }, 'a1');
    assert.match(await (await postTo(dir, 'chatgpt', {stream:true})).text(), /\[DONE\]/);
    for (const [errorStatus, expected] of [[429,429], [401,401], [403,403], [500,500]]) {
      status = errorStatus;
      const res = await postTo(dir, 'chatgpt');
      assert.equal(res.status, expected);
      await res.text();
    }
    const log = await fs.readFile(file, 'utf8');
    assert.ok(!log.includes(fake), 'credential leaked to usage.jsonl');
    const rows = log.trimEnd().split('\n').map(JSON.parse);
    const meta = {account:'a1', provider:'chatgpt', model:'fixture'};
    assert.deepEqual(rows.map(({ts, ...row}) => row), [
      {...meta, status:200, ...counts},
      ...[429,401,403,500].map(status => ({...meta, status, ...unknown}))
    ]);
    // Pad to the exact limit without adding synthetic requests; next append replaces the backup.
    const old = {...rows[1], ts:new Date(Date.now() - 25 * 3600000).toISOString()};
    const retained = log + JSON.stringify(old) + '\n';
    await fs.appendFile(file, JSON.stringify(old) + '\n');
    await fs.truncate(file, 1024 * 1024);
    await fs.writeFile(file + '.1', 'previous rotation', {mode:0o600});
    status = 429;
    const limited = await postTo(dir, 'chatgpt');
    assert.equal(limited.status, 429);
    await limited.text();
    const rotated = await fs.readFile(file + '.1', 'utf8');
    assert.equal(rotated.length, 1024 * 1024);
    assert.ok(rotated.startsWith(retained));
    assert.ok(!rotated.includes(fake), 'credential leaked to usage.jsonl.1');
    const current = await fs.readFile(file, 'utf8');
    assert.ok(!current.includes(fake), 'credential leaked to new usage.jsonl');
    const latest = JSON.parse(current);
    assert.deepEqual(latest, {ts:latest.ts, ...meta, status:429, ...unknown});
    if (process.platform !== 'win32') {
      for (const name of [file, file + '.1']) assert.equal((await fs.stat(name)).mode & 0o777, 0o600);
    }
    const output = report('a1');
    assert.ok(!output.includes(fake), 'credential leaked to usage output');
    const recent = {requests:5, ...counts, rate_limits:2, last_429:latest.ts, unknown_usage:4};
    const accountReport = {account:'a1', last_24h:recent, all_time:{...recent, requests:6, rate_limits:3, unknown_usage:5}};
    assert.deepEqual(JSON.parse(output), accountReport);
    await server.stop();
    server = null;

    for (const provider of ['copilot', 'copilot-cli']) {
      server = await listen(root, provider, 'fixture', async () => ({role:'assistant', content:fake}));
      assert.equal((await (await postTo(root, provider)).json()).choices[0].message.content, fake);
      await server.stop();
      server = null;
    }
    const desktopLog = await fs.readFile(path.join(root, 'usage.jsonl'), 'utf8');
    assert.ok(!desktopLog.includes(fake), 'credential leaked to desktop usage.jsonl');
    assert.deepEqual(desktopLog.trimEnd().split('\n').map(JSON.parse).map(({ts, ...row}) => row),
      ['copilot', 'copilot-cli'].map(provider => ({...meta, provider, account:null, status:200, ...unknown})));
    const desktop = {requests:2, prompt_tokens:0, completion_tokens:0, total_tokens:0, cached_tokens:0,
      rate_limits:0, last_429:null, unknown_usage:2};
    const allOutput = report();
    assert.ok(!allOutput.includes(fake), 'credential leaked to unfiltered usage output');
    assert.deepEqual(allOutput.trimEnd().split('\n').map(JSON.parse),
      [accountReport, {account:null, last_24h:desktop, all_time:desktop}]);
  } finally {
    await server?.stop();
    await fs.rm(root, {recursive:true, force:true});
  }
});


test('Copilot passes tool definitions and results through the public language-model API', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-vscode-copilot-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  class Text { constructor(value) { this.value = value; } }
  class Call { constructor(callId,name,input) { Object.assign(this,{callId,name,input}); } }
  class Result { constructor(id,parts) { Object.assign(this,{id,parts}); } }
  class Cancel { constructor() { this.token = {}; } cancel() {} dispose() {} }
  const api = {LanguageModelChatMessage:{User:content=>({role:'user',content}),Assistant:content=>({role:'assistant',content})},
    LanguageModelTextPart:Text,LanguageModelToolCallPart:Call,LanguageModelToolResultPart:Result,CancellationTokenSource:Cancel};
  const model = {sendRequest:async (messages,options) => {
    assert.equal(messages[2].content[0].name,'read_file');
    assert.equal(messages[3].content[0].id,call.id);
    assert.equal(options.tools[0].name,tool.function.name);
    return {stream:[new Text('Reading.'),new Call(call.id,call.function.name,{path:'x'})],
      get text() { throw Error('Do not read the text stream'); }, quota:{remaining:'private-quota'}};
  }};
  const answer = await copilotComplete(api,model,dir)(body,new AbortController().signal);
  assert.deepEqual(answer,{role:'assistant',content:'Reading.',tool_calls:[call]});
  if (process.env.FLYWHEEL_PROBE_HEADERS !== '0') {
    assert.deepEqual(JSON.parse(await fs.readFile(path.join(dir, 'header-names.json'), 'utf8')), {
      copilot:{status:null,names:['quota']}
    });
  } else {
    assert.deepEqual(await fs.readdir(dir), []);
  }
});

test('loopback bridge requires its session token, pins the model, and stops on disconnect', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'fw-model-'));
  let server;
  try {
    let calls = 0;
    server = await listen(dir,'copilot','fixture',async () => { calls++; return {role:'assistant',content:null,tool_calls:[call]}; });
    const record = JSON.parse(await fs.readFile(path.join(dir,'copilot.json')));
    const url = 'http://127.0.0.1:'+record.port+'/copilot/v1/chat/completions';
    const post = (token,request,headers={}) => fetch(url,{method:'POST',
      headers:{Authorization:'Bearer '+token,...headers},body:JSON.stringify(request)});
    assert.equal((await post('other',body)).status,401);
    assert.equal((await post(record.token,body,{Origin:'https://wrong.invalid'})).status,401);
    assert.equal((await post(record.token,{...body,model:'other'})).status,400);
    assert.equal(calls,0);
    const regular = await post(record.token,body);
    assert.deepEqual((await regular.json()).choices[0].message.tool_calls,[call]);
    const streaming = await post(record.token,{...body,stream:true});
    const sse = await streaming.text();
    assert.match(sse,/"finish_reason":"tool_calls"/);
    assert.match(sse,/data: \[DONE\]/);
    assert.equal(calls,2);
    server.stop(); server = null;
    await assert.rejects(post(record.token,body));
  } finally { server?.stop(); await fs.rm(dir,{recursive:true,force:true}); }
});

test('stop() deletes its own descriptor and a failed descriptor write leaves no temporary file', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'fw-descriptor-'));
  const reply = async () => ({role:'assistant',content:'ok'});
  const descriptor = path.join(dir,'copilot.json');
  const read = async () => JSON.parse(await fs.readFile(descriptor,'utf8'));
  const servers = [];
  try {
    const first = await listen(dir,'copilot','fixture',reply); servers.push(first);
    const firstToken = (await read()).token;
    await first.stop();
    await assert.rejects(fs.stat(descriptor),{code:'ENOENT'});
    await first.stop();  // already gone: still resolves
    // A later run replaces the descriptor (a model switch listens before it stops the old bridge);
    // stopping the earlier run must leave the live one's descriptor in place.
    const older = await listen(dir,'copilot','fixture',reply); servers.push(older);
    const newer = await listen(dir,'copilot','fixture',reply); servers.push(newer);
    const live = await read();
    assert.notEqual(live.token,firstToken);
    await older.stop();
    assert.deepEqual(await read(),live);
    await newer.stop();
    await assert.rejects(fs.stat(descriptor),{code:'ENOENT'});
    // The descriptor cannot be written (its name is taken by a directory): listen fails, removes its
    // temporary file, and stop() on that path leaves what was there alone.
    await fs.mkdir(path.join(dir,'chatgpt.json'));
    await assert.rejects(listen(dir,'chatgpt','fixture',reply));
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual((await fs.readdir(dir)).filter(name => name.endsWith('.tmp')),[]);
    assert.ok((await fs.stat(path.join(dir,'chatgpt.json'))).isDirectory());
  } finally { await Promise.all(servers.map(s => s.stop())); await fs.rm(dir,{recursive:true,force:true}); }
});

test('ChatGPT sign-in exercises PKCE, loopback state, signed identity, consent, and account-specific models', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-sign-in-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  const native = global.fetch;
  const {privateKey,publicKey} = crypto.generateKeyPairSync('rsa',{modulusLength:2048});
  const key = {...publicKey.export({format:'jwk'}),kid:'test'};
  const store = new Map(), secret = new Map();
  const ctx = {dir, globalState:{get:k=>store.get(k),update:(k,v)=>store.set(k,v)},
    secrets:{get:k=>secret.get(k),store:(k,v)=>secret.set(k,v)}};
  let auth, token, claims;
  const open = async url => {
    auth = new URL(url).searchParams;
    assert.equal(auth.get('client_id'),'dynamic_agent_client');
    assert.match(auth.get('ext_agent_host_id'),/^urn:uuid:/);
    const callback = new URL(auth.get('redirect_uri'));
    callback.search = new URLSearchParams({code:'test-code',state:'wrong',client_id:'issued'}).toString();
    assert.equal((await native(callback)).status,400);
    callback.searchParams.set('state',auth.get('state'));
    assert.equal((await native(callback)).status,200);
    return true;
  };
  global.fetch = async (url,options) => {
    if (url.endsWith('/oauth/token')) {
      assert.equal(options.body.get('client_id'),'issued');
      assert.equal(options.body.get('redirect_uri'),auth.get('redirect_uri'));
      assert.equal(auth.get('code_challenge'),crypto.createHash('sha256').update(options.body.get('code_verifier')).digest('base64url'));
      claims = {iss:'https://auth.openai.com',aud:'issued',sub:'alice',iat:Math.floor(Date.now()/1000),
        exp:Math.floor(Date.now()/1000)+600,nonce:auth.get('nonce')};
      const signed = [{alg:'RS256',kid:'test'},claims].map(x=>Buffer.from(JSON.stringify(x)).toString('base64url')).join('.');
      token = signed + '.' + crypto.sign('RSA-SHA256',Buffer.from(signed),privateKey).toString('base64url');
      return Response.json({access_token:'synthetic-access',refresh_token:'synthetic-refresh',expires_in:3600,
        token_type:'bearer',scope:'resource.invoke chatgpt.tokens.use.direct',id_token:token});
    }
    if (url.endsWith('jwks.json')) return Response.json({keys:[key]});
    assert.equal(options.headers.Authorization,'Bearer synthetic-access');
    if (url.endsWith('/models')) return Response.json({models:[{visibility:'list',slug:'fixture',display_name:'Fixture'}]});
    assert.equal(url,'https://api.openai.com/v1/responses');
    return new Response('data: '+JSON.stringify({type:'response.completed',response:{output:[
      {type:'message',content:[{type:'output_text',text:'ok'}]}]}})+'\n\n');
  };
  try {
    const result = await connect(ctx,open);
    assert.equal(result.models[0].id,'fixture');
    assert.equal((await result.complete(body,new AbortController().signal)).content,'ok');
    assert.equal(JSON.parse(secret.get('chatgpt')).subject,'alice');
    assert.throws(()=>identity(token,[key],'issued','wrong'),/claims/);
    assert.throws(()=>identity(token,[key],'other',claims.nonce),/claims/);
    assert.throws(()=>identity(token,[{...key,kid:'other'}],'issued',claims.nonce),/signature/);
    assert.throws(()=>credential({scope:'openid',token_type:'bearer',expires_in:3600,access_token:'identity-only'}),/usage was not granted/);
  } finally { global.fetch = native; }
});

test('models can be switched or reconnected while the previous success notification is open', async () => {
  const Module = require('node:module');
  const commands = new Map(), sessions = [], notices = [];
  let model = 'first', confirm = true;
  const status = {show(){},hide(){}};
  const vscode = {
    StatusBarAlignment:{Right:2}, env:{},
    lm:{selectChatModels:async () => [{id:model,name:model}]},
    commands:{registerCommand(id,fn) { commands.set(id,fn); return {dispose(){}}; }},
    window:{
      createStatusBarItem:()=>status,
      showQuickPick:async choices => choices.find(c=>c.id==='copilot') || choices[0],
      showWarningMessage:async () => confirm ? 'Connect' : undefined,
      showInformationMessage(message) {
        if (message.startsWith('Connected')) return new Promise(resolve=>notices.push(resolve));
        return Promise.resolve();
      },
      showErrorMessage(message) { throw Error(message); }
    }
  };
  const key = require.resolve('../desktop/subscriptions/extension');
  const original = Module._load, cached = require.cache[key];
  delete require.cache[key];
  let activate;
  try {
    Module._load = function(name,...args) {
      if (name === 'vscode') return vscode;
      if (name === './bridge') return {listen:async (_dir,_provider,id)=>{
        const session = {id,stopped:false,async stop(){this.stopped=true;}};
        sessions.push(session);
        return session;
      }};
      return original.call(this,name,...args);
    };
    ({activate} = require(key));
  } finally {
    Module._load = original;
    if (cached) require.cache[key] = cached;
    else delete require.cache[key];
  }
  activate({subscriptions:[]});
  const connect = commands.get('flywheel.connect'), stop = commands.get('flywheel.stop');
  const settle = () => new Promise(resolve=>setImmediate(resolve));
  try {
    const first = connect();
    await settle();
    assert.equal(notices.length,1);
    await stop();
    model = 'second';
    const second = connect();
    await settle();
    assert.deepEqual(sessions.map(s=>s.id),['first','second']);
    assert.ok(sessions[0].stopped);
    confirm = false;
    await connect();
    assert.equal(sessions[1].stopped,false);
    model = 'third'; confirm = true;
    const third = connect();
    await settle();
    assert.deepEqual(sessions.map(s=>s.id),['first','second','third']);
    assert.ok(sessions[1].stopped);
    notices.forEach(done=>done());
    await Promise.all([first,second,third]);
  } finally { notices.forEach(done=>done()); await stop(); }
});

test('Claude handoff opens the installed interactive client with only the chosen brief', async () => {
  const Module = require('node:module');
  const manifest = require('../desktop/subscriptions/package.json');
  const root = await fs.mkdtemp(path.join(os.tmpdir(),'fw-brief-'));
  const brief = path.join(root,'selected.md');
  const commands = new Map();
  let terminal, options, onClose;
  const mock = {
    StatusBarAlignment:{Right:2},
    commands:{registerCommand(id,fn) { commands.set(id,fn); return {dispose(){}}; }},
    window:{
      createStatusBarItem:()=>({hide(){}}),
      showOpenDialog:async () => [{scheme:'file',fsPath:brief}],
      createTerminal(settings) { options = settings; terminal = {show(){}}; return terminal; },
      onDidCloseTerminal(fn) { onClose=fn; return {dispose(){}}; },
      showErrorMessage(msg) { throw new Error(msg); }
    }
  };
  const original = Module._load;
  try {
    await fs.writeFile(brief,'Exact evidence\n');
    Module._load = function(name,...args) { return name === 'vscode' ? mock : original.call(this,name,...args); };
    const extension = require('../desktop/subscriptions/extension');
    Module._load = original;
    extension.activate({subscriptions:[]});
    for (const {command} of manifest.contributes.commands) assert.ok(commands.has(command));
    await commands.get('flywheel.claude')();
    assert.equal(options.shellPath,'claude');
    assert.ok(!options.shellArgs.includes('-p'));
    assert.equal(await fs.readFile(path.join(options.cwd,'brief.md'),'utf8'),'Exact evidence\n');
    assert.deepEqual(await fs.readdir(options.cwd),['brief.md']);
    onClose(terminal);
  } finally {
    Module._load = original;
    await fs.rm(root,{recursive:true,force:true});
  }
});

test('headless: lock comes before any credential use; stale locks are replaced; no refresh while served', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-headless-lock-'));
  process.env.FLYWHEEL_SUBSCRIPTIONS_DIR = root;
  delete require.cache[require.resolve('../desktop/subscriptions/headless')];
  const headless = require('../desktop/subscriptions/headless');
  try {
    const dir = headless.accountDir('a1');
    await fs.mkdir(dir, {recursive:true, mode:0o700});
    const lock = path.join(dir, 'serve.lock');
    // A live holder (this process): serve, status and check all stop at the lock, before looking for a credential.
    await fs.writeFile(lock, String(process.pid), {mode:0o600});
    await assert.rejects(headless.serve('a1'), /already served by process/);
    await assert.rejects(headless.inspect('a1', 'status'), /already served by process/);
    await assert.rejects(headless.inspect('a1', 'check'), /already served by process/);
    assert.equal(await fs.readFile(lock, 'utf8'), String(process.pid));
    // A dead holder is replaced; this account has no credential, so the command then fails on that and releases the lock.
    const {spawnSync} = require('node:child_process');
    const dead = Number(spawnSync(process.execPath, ['-e', 'process.stdout.write(String(process.pid))']).stdout);
    await fs.writeFile(lock, String(dead), {mode:0o600});
    await assert.rejects(headless.serve('a1'), /has no credential/);
    await assert.rejects(fs.stat(lock));
    await fs.writeFile(lock, 'garbage', {mode:0o600});
    await assert.rejects(headless.inspect('a1', 'status'), /has no credential/);
    await assert.rejects(fs.stat(lock));
  } finally {
    delete process.env.FLYWHEEL_SUBSCRIPTIONS_DIR;
    await fs.rm(root, {recursive:true, force:true});
  }
});

test('headless: FLYWHEEL_SUBSCRIPTIONS_DIR=. terminates and only touches the normalized base', async () => {
  const cwd = process.cwd();
  const root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'fw-headless-dot-')));
  const parent = path.dirname(root);
  const before = (await fs.stat(parent)).mode;
  process.chdir(root);
  process.env.FLYWHEEL_SUBSCRIPTIONS_DIR = '.';
  delete require.cache[require.resolve('../desktop/subscriptions/headless')];
  try {
    const headless = require('../desktop/subscriptions/headless');
    assert.equal(headless.base, root);
    await headless.start('a1');
    if (process.platform !== 'win32') {  // Windows reports a synthetic mode; access is ACL-based
      assert.equal((await fs.stat(root)).mode & 0o077, 0);
      assert.equal((await fs.stat(headless.accountDir('a1'))).mode & 0o077, 0);
      assert.equal((await fs.stat(parent)).mode, before);
    }
  } finally {
    process.chdir(cwd);
    delete process.env.FLYWHEEL_SUBSCRIPTIONS_DIR;
    await fs.rm(root, {recursive:true, force:true});
  }
});

test('headless sign-in: link, pasted redirect, account separation, private files', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-headless-'));
  process.env.FLYWHEEL_SUBSCRIPTIONS_DIR = root;
  delete require.cache[require.resolve('../desktop/subscriptions/headless')];
  const headless = require('../desktop/subscriptions/headless');
  const chatgpt = require('../desktop/subscriptions/chatgpt');
  const originals = {grant:chatgpt.grant, request:chatgpt.request, identity:chatgpt.identity};
  try {
    await assert.rejects(headless.start('../x'), /Account names/);
    await assert.rejects(headless.finish('a1', 'http://127.0.0.1:1/auth/callback?code=c&state=s'), /No sign-in is waiting/);
    const link = new URL(await headless.start('a1'));
    assert.equal(link.origin + link.pathname, 'https://auth.openai.com/api/accounts/authorize');
    const q = link.searchParams;
    assert.equal(q.get('client_id'), 'dynamic_agent_client');
    assert.equal(q.get('agent_name_hint'), 'Flywheel');
    assert.match(q.get('ext_agent_host_id'), /^urn:uuid:[0-9a-f-]{36}$/);
    assert.match(q.get('redirect_uri'), /^http:\/\/127\.0\.0\.1:\d+\/auth\/callback$/);
    assert.ok(q.get('scope').split(' ').includes('chatgpt.tokens.use.direct'));
    assert.equal(q.get('resource'), 'https://api.openai.com/v1');
    assert.equal(q.get('code_challenge_method'), 'S256');
    const pending = JSON.parse(await fs.readFile(path.join(headless.accountDir('a1'), 'pending.json')));
    assert.equal(q.get('code_challenge'), crypto.createHash('sha256').update(pending.verifier).digest('base64url'));
    if (process.platform !== 'win32') {  // Windows reports a synthetic mode; access is ACL-based
      for (const file of [root, path.join(root, 'accounts'), headless.accountDir('a1'), path.join(root, 'host.json'),
                          path.join(headless.accountDir('a1'), 'pending.json')])
        assert.equal((await fs.stat(file)).mode & 0o077, 0, file);
    }
    const redirect = q.get('redirect_uri');
    const good = state => redirect + '?code=the-code&state=' + state + '&client_id=oaiapp_1';
    await assert.rejects(headless.finish('a1', 'not a url'), /not a URL/);
    await assert.rejects(headless.finish('a1', 'http://127.0.0.1:9/auth/callback?code=c&state=' + pending.state), /not the redirect/);
    await assert.rejects(headless.finish('a1', good('wrong')), /state does not match/);
    // the failed attempts above did not use the pending sign-in up, except a state mismatch which is checked first
    await headless.start('a1');
    const again = JSON.parse(await fs.readFile(path.join(headless.accountDir('a1'), 'pending.json')));
    const redirect2 = new URL(again.redirect);
    const calls = [];
    chatgpt.grant = async params => { calls.push(params); return {access_token:'acc', refresh_token:'ref', token_type:'Bearer', expires_in:3600,
      scope:'openid chatgpt.tokens.use.direct resource.invoke offline_access', id_token:'id'}; };
    chatgpt.request = async () => ({json:async () => ({keys:[]})});
    let expect = again;
    chatgpt.identity = (token, keys, client, nonce) => { assert.equal(nonce, expect.nonce); return 'subject-one'; };
    const done = await headless.finish('a1', redirect2.origin + redirect2.pathname + '?code=the-code&state=' + again.state + '&client_id=oaiapp_1');
    assert.equal(done.account, 'a1');
    assert.equal(calls[0].redirect_uri, again.redirect);
    assert.equal(calls[0].code_verifier, again.verifier);
    assert.equal(calls[0].client_id, 'oaiapp_1');
    const saved = JSON.parse(await fs.readFile(path.join(headless.accountDir('a1'), 'credential.json')));
    assert.deepEqual([saved.access, saved.refresh, saved.client, saved.subject], ['acc', 'ref', 'oaiapp_1', 'subject-one']);
    if (process.platform !== 'win32')  // Windows reports a synthetic mode; access is ACL-based
      assert.equal((await fs.stat(path.join(headless.accountDir('a1'), 'credential.json'))).mode & 0o077, 0);
    await assert.rejects(fs.stat(path.join(headless.accountDir('a1'), 'pending.json')));
    // the same ChatGPT identity cannot be stored under a second name
    await headless.start('a2');
    const second = JSON.parse(await fs.readFile(path.join(headless.accountDir('a2'), 'pending.json')));
    expect = second;
    const r2 = new URL(second.redirect);
    await assert.rejects(headless.finish('a2', r2.origin + r2.pathname + '?code=c&state=' + second.state + '&client_id=oaiapp_2'),
      /already stored as "a1"/);
    // a code is used once: the pending record is gone even when the exchange fails
    await assert.rejects(fs.stat(path.join(headless.accountDir('a2'), 'pending.json')));
    // the file-backed context hands the bridge this account's credential and registration
    const ctx = headless.fileContext('a1');
    await ctx.init();
    assert.equal(JSON.parse(await ctx.secrets.get('chatgpt')).refresh, 'ref');
    assert.equal(ctx.globalState.get('chatgptRegistration'), 'oaiapp_1');
    assert.match(ctx.globalState.get('chatgptHost'), /^urn:uuid:/);
  } finally {
    Object.assign(chatgpt, originals);
    delete process.env.FLYWHEEL_SUBSCRIPTIONS_DIR;
    await fs.rm(root, {recursive:true, force:true});
  }
});

test('headless: finish refuses while a bridge serves the account', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-headless-finish-lock-'));
  process.env.FLYWHEEL_SUBSCRIPTIONS_DIR = root;
  delete require.cache[require.resolve('../desktop/subscriptions/headless')];
  const headless = require('../desktop/subscriptions/headless');
  const chatgpt = require('../desktop/subscriptions/chatgpt');
  const originals = {grant:chatgpt.grant, request:chatgpt.request, identity:chatgpt.identity};
  let unlock;
  try {
    const dir = headless.accountDir('a1');
    const credentialFile = path.join(dir, 'credential.json'), pendingFile = path.join(dir, 'pending.json');
    const lock = path.join(dir, 'serve.lock');
    await headless.start('a1');
    const pending = JSON.parse(await fs.readFile(pendingFile));
    const redirect = new URL(pending.redirect);
    const pasted = redirect.origin + redirect.pathname + '?code=the-code&state=' + pending.state + '&client_id=oaiapp_1';
    let grants = 0;
    chatgpt.grant = async () => { grants++; return {access_token:'acc', refresh_token:'ref', token_type:'Bearer', expires_in:3600,
      scope:'openid chatgpt.tokens.use.direct resource.invoke offline_access', id_token:'id'}; };
    chatgpt.request = async () => ({json:async () => ({keys:[]})});
    chatgpt.identity = () => 'subject-one';
    // Held exactly as serve holds it: lockAccount in this (live) process.
    unlock = await headless.lockAccount('a1');
    await assert.rejects(headless.finish('a1', pasted), new RegExp('^Error: Account "a1" is already served by process ' + process.pid + '$'));
    await assert.rejects(fs.stat(credentialFile), {code:'ENOENT'});
    assert.equal(grants, 0, 'no code exchange while the account is served');
    assert.equal(await fs.readFile(lock, 'utf8'), String(process.pid), 'the holder keeps its lock');
    assert.deepEqual(JSON.parse(await fs.readFile(pendingFile)), pending, 'the waiting sign-in is not used up');
    // Once the bridge lets go, the same pasted URL completes the sign-in and releases the lock again.
    await unlock(); unlock = null;
    const done = await headless.finish('a1', pasted);
    assert.equal(done.account, 'a1');
    assert.equal(grants, 1);
    assert.equal(JSON.parse(await fs.readFile(credentialFile)).refresh, 'ref');
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});
    // A finish that fails after taking the lock still releases it.
    await assert.rejects(headless.finish('a1', pasted), /No sign-in is waiting/);
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});
  } finally {
    await unlock?.();
    Object.assign(chatgpt, originals);
    delete process.env.FLYWHEEL_SUBSCRIPTIONS_DIR;
    await fs.rm(root, {recursive:true, force:true});
  }
});

// Track A: the refresh half. Every provider below is a stub on global.fetch; tokens are synthetic.
test('a rejected request keeps the provider reset window on the error', async () => {
  const {request} = require('../desktop/subscriptions/chatgpt');
  const native = global.fetch;
  let reply;
  global.fetch = async () => reply();
  try {
    reply = () => new Response(JSON.stringify({error:{resets_in_seconds:90}}),
      {status:429, headers:{'Retry-After':'120', 'Content-Type':'application/json'}});
    let err = await request('https://provider.invalid/x').catch(e => e);
    assert.equal(err.status, 429);
    assert.equal(err.message, 'OpenAI declined the request (429).');
    assert.equal(err.retryAfterSeconds, 120);
    assert.ok(Math.abs(err.resetAt - (Date.now() / 1000 + 90)) < 5, String(err.resetAt));
    reply = () => new Response(JSON.stringify({error:{resets_in_seconds:90}}), {status:429});
    err = await request('https://provider.invalid/x').catch(e => e);
    assert.equal(err.status, 429);
    assert.equal(err.retryAfterSeconds, null);
    assert.ok(Math.abs(err.resetAt - (Date.now() / 1000 + 90)) < 5, String(err.resetAt));
    reply = () => new Response('not json at all', {status:429});
    err = await request('https://provider.invalid/x').catch(e => e);
    assert.equal(err.status, 429);
    assert.equal(err.retryAfterSeconds, null);
    assert.equal(err.resetAt, null);
  } finally { global.fetch = native; }
});

// A synthetic seat: an in-memory credential store and a private temp directory for the header probe.
async function seat(t, saved = {}) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-seat-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  const secret = new Map([['chatgpt', JSON.stringify({scope:'resource.invoke chatgpt.tokens.use.direct',
    access:'synthetic-access-0', refresh:'synthetic-refresh-0', expiry:Date.now() + 45000, client:'oaiapp_1', ...saved})]]);
  const state = new Map();
  const ctx = {dir, globalState:{get:k => state.get(k), update:async (k, v) => state.set(k, v)},
    secrets:{get:async k => secret.get(k), store:async (k, v) => secret.set(k, v)}};
  return {ctx, secret, stored:() => JSON.parse(secret.get('chatgpt'))};
}
const grantReply = n => Response.json({access_token:'synthetic-access-' + n, refresh_token:'synthetic-refresh-' + n,
  expires_in:60, token_type:'bearer', scope:'resource.invoke chatgpt.tokens.use.direct'});
const catalogReply = () => Response.json({models:[{visibility:'list', slug:'fixture', display_name:'Fixture'}]});
const sseReply = text => new Response('data: ' + JSON.stringify({type:'response.completed', response:{output:[
  {type:'message', content:[{type:'output_text', text}]}]}}) + '\n\n');
const noBrowser = calls => async () => { calls.push('openBrowser'); return false; };

test('connect exposes a refresh that forces a grant and returns only the lifetime', async t => {
  const {ctx, stored} = await seat(t);
  const native = global.fetch, grants = [], browser = [];
  global.fetch = async (url, options = {}) => {
    if (url.endsWith('/oauth/token')) { grants.push(new URLSearchParams(options.body)); return grantReply(grants.length); }
    if (url.endsWith('/models')) return catalogReply();
    throw new Error('unexpected ' + url);
  };
  try {
    const before = stored().expiry;
    const connection = await connect(ctx, noBrowser(browser));
    assert.equal(grants.length, 0, 'a fresh token is not refreshed at connect');
    assert.equal(typeof connection.refresh, 'function');
    const result = await connection.refresh();
    assert.equal(grants.length, 1);
    assert.equal(grants[0].get('grant_type'), 'refresh_token');
    assert.equal(grants[0].get('refresh_token'), 'synthetic-refresh-0');
    const after = stored();
    assert.ok(after.expiry > before, 'stored expiry moved forward');
    assert.deepEqual([after.access, after.refresh], ['synthetic-access-1', 'synthetic-refresh-1']);
    assert.deepEqual(Object.keys(result).sort(), ['expires_in', 'expiry']);
    assert.deepEqual(result, {expiry:after.expiry, expires_in:60});
    assert.doesNotMatch(JSON.stringify(result), /synthetic/);
    assert.deepEqual(browser, []);
  } finally { global.fetch = native; }
});

test('a 401 on a completion refreshes once and retries', async t => {
  const {ctx} = await seat(t);
  const native = global.fetch, grants = [], browser = [], bearers = [];
  let answers;
  global.fetch = async (url, options = {}) => {
    if (url.endsWith('/oauth/token')) { grants.push(new URLSearchParams(options.body)); return grantReply(grants.length); }
    if (url.endsWith('/models')) return catalogReply();
    assert.equal(url, 'https://api.openai.com/v1/responses');
    bearers.push(options.headers.Authorization);
    return answers.shift() === 401 ? new Response('{"error":{"code":"token_expired"}}', {status:401}) : sseReply('ok');
  };
  try {
    const connection = await connect(ctx, noBrowser(browser));
    answers = [401, 200];
    assert.equal((await connection.complete(body, new AbortController().signal)).content, 'ok');
    assert.equal(bearers.length, 2);
    assert.deepEqual(bearers, ['Bearer synthetic-access-0', 'Bearer synthetic-access-1']);
    assert.equal(grants.length, 1);
    assert.equal(grants[0].get('grant_type'), 'refresh_token');
    // A second 401 propagates after exactly one more refresh: no loop.
    answers = [401, 401, 200];
    bearers.length = 0;
    await assert.rejects(connection.complete(body, new AbortController().signal),
      {status:401, message:'OpenAI declined the request (401).'});
    assert.equal(bearers.length, 2);
    assert.equal(grants.length, 2);
    assert.deepEqual(browser, []);
  } finally { global.fetch = native; }
});

test('a 401 on the catalog refreshes before asking anyone to sign in', async t => {
  const native = global.fetch, grants = [], browser = [], catalog = [];
  let modelAnswers, grantStatus = 200;
  global.fetch = async (url, options = {}) => {
    if (url.endsWith('/oauth/token')) {
      grants.push(new URLSearchParams(options.body));
      return grantStatus === 200 ? grantReply(grants.length)
        : new Response('{"error":"invalid_grant"}', {status:grantStatus, headers:{'Content-Type':'application/json'}});
    }
    assert.ok(url.endsWith('/models'), url);
    catalog.push(options.headers.Authorization);
    return modelAnswers.shift() === 401 ? new Response('{}', {status:401}) : catalogReply();
  };
  try {
    modelAnswers = [401, 200];
    const connection = await connect((await seat(t)).ctx, noBrowser(browser));
    assert.deepEqual(connection.models, [{label:'Fixture', id:'fixture'}]);
    assert.deepEqual(catalog, ['Bearer synthetic-access-0', 'Bearer synthetic-access-1']);
    assert.equal(grants.length, 1);
    assert.deepEqual(browser, []);
    // Only when the refresh is refused does the catalog fall back to a sign-in.
    modelAnswers = [401];
    grantStatus = 400;
    await assert.rejects(connect((await seat(t)).ctx, noBrowser(browser)), /Could not open ChatGPT sign-in/);
    assert.equal(grants.length, 2);
    assert.deepEqual(browser, ['openBrowser']);
  } finally { global.fetch = native; }
});

test('the bridge serves a refresh route that never leaks a token', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-refresh-route-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  let server, other, outcome, calls = 0;
  const leak = 'synthetic-refresh-leak';
  const refreshStub = async signal => { calls++; assert.ok(signal instanceof AbortSignal); return outcome(); };
  try {
    server = await listen(dir, 'chatgpt', 'fixture', async () => ({role:'assistant', content:'ok'}), null, refreshStub);
    const {token, port} = JSON.parse(await fs.readFile(path.join(dir, 'chatgpt.json')));
    const url = 'http://127.0.0.1:' + port + '/chatgpt/refresh';
    const post = (bearer, headers = {}) => fetch(url, {method:'POST', headers:{Authorization:'Bearer ' + bearer, ...headers}});
    outcome = () => ({expiry:1234567890123, expires_in:60, access:leak, refresh:leak});
    let res = await post(token);
    assert.equal(res.status, 200);
    let text = await res.text();
    assert.deepEqual(JSON.parse(text), {refreshed:true, expiry:1234567890123, expires_in:60});
    assert.ok(!text.includes(leak) && !text.includes(token), 'refresh reply leaked a token');
    assert.equal(calls, 1);
    assert.equal((await post('wrong')).status, 401);
    assert.equal((await post(token, {Origin:'https://wrong.invalid'})).status, 401);
    assert.equal((await fetch(url, {headers:{Authorization:'Bearer ' + token}})).status, 404);
    assert.equal(calls, 1, 'a rejected caller never reaches the refresh');
    outcome = () => { throw Object.assign(new Error(leak + ' rejected'), {status:400, code:'invalid_grant'}); };
    res = await post(token);
    assert.equal(res.status, 401);
    text = await res.text();
    assert.equal(JSON.parse(text).error.code, 'needs_login');
    assert.ok(!text.includes(leak), 'error reply leaked the error text');
    outcome = () => { throw new Error(leak + ' boom'); };
    res = await post(token);
    assert.equal(res.status, 502);
    text = await res.text();
    assert.equal(JSON.parse(text).error.code, 'provider_error');
    assert.ok(!text.includes(leak), 'error reply leaked the error text');
    // A bridge without a refresh callback (copilot, the VS Code extension) has no such route.
    other = await listen(path.join(dir, 'other'), 'copilot', 'fixture', async () => ({role:'assistant', content:'ok'}));
    const record = JSON.parse(await fs.readFile(path.join(dir, 'other', 'copilot.json')));
    res = await fetch('http://127.0.0.1:' + record.port + '/copilot/refresh', {method:'POST', headers:{Authorization:'Bearer ' + record.token}});
    assert.equal(res.status, 404);
    assert.equal((await res.json()).error.message, 'Unknown subscription route');
    // A hung grant cannot hold a controller in `active`: stop() still finishes.
    outcome = () => new Promise(() => {});
    const started = calls;
    const hung = post(token).catch(e => e);
    for (let i = 0; calls === started && i < 400; i++) await new Promise(resolve => setTimeout(resolve, 5));
    assert.equal(calls, started + 1, 'the hung refresh was reached');
    let timer;
    await Promise.race([server.stop(), new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('stop() hung')), 2000); })]);
    clearTimeout(timer);
    server = null;
    await hung;
  } finally { await server?.stop(); await other?.stop(); }
});

test('a provider error carries its reset window through the bridge', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-envelope-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  let failure, server;
  try {
    server = await listen(dir, 'chatgpt', 'fixture', async () => { throw failure; }, 'a1');
    const {token, port} = JSON.parse(await fs.readFile(path.join(dir, 'chatgpt.json')));
    const post = () => fetch('http://127.0.0.1:' + port + '/chatgpt/v1/chat/completions', {method:'POST',
      headers:{Authorization:'Bearer ' + token}, body:JSON.stringify(body)});
    failure = Object.assign(new Error('synthetic'), {status:429, retryAfterSeconds:120});
    let res = await post();
    assert.equal(res.status, 429);
    assert.deepEqual(await res.json(), {error:{
      message:'Subscription request failed (provider status 429, Error). Check sign-in, selected model, reasoning effort and plan allowance.',
      provider_status:429, provider_code:null, retry_after_seconds:120, reset_at:null}});
    failure = Object.assign(new Error('synthetic'), {status:429, resetAt:1800000000});
    res = await post();
    assert.equal(res.status, 429);
    assert.deepEqual((await res.json()).error, {
      message:'Subscription request failed (provider status 429, Error). Check sign-in, selected model, reasoning effort and plan allowance.',
      provider_status:429, provider_code:null, retry_after_seconds:null, reset_at:1800000000});
    failure = new Error('synthetic');
    res = await post();
    assert.equal(res.status, 502);
    assert.deepEqual((await res.json()).error, {
      message:'Subscription request failed (provider error, no status, Error). Check sign-in, selected model, reasoning effort and plan allowance.',
      provider_status:null, provider_code:null, retry_after_seconds:null, reset_at:null});
    // The provider's own code, when it names one, is the only thing that says what a 400 was about.
    failure = Object.assign(new Error('synthetic'), {status:400, providerCode:'unsupported_value'});
    res = await post();
    assert.equal(res.status, 400);
    assert.deepEqual((await res.json()).error, {
      message:'Subscription request failed (provider status 400, Error, provider code unsupported_value). Check sign-in, '
        + 'selected model, reasoning effort and plan allowance.',
      provider_status:400, provider_code:'unsupported_value', retry_after_seconds:null, reset_at:null});
    // A code that is not a short token is not carried, so nothing free-form leaves the bridge.
    failure = Object.assign(new Error('synthetic'), {status:400, providerCode:'bad code with spaces'});
    res = await post();
    assert.deepEqual((await res.json()).error, {
      message:'Subscription request failed (provider status 400, Error). Check sign-in, selected model, reasoning effort '
        + 'and plan allowance.',
      provider_status:400, provider_code:null, retry_after_seconds:null, reset_at:null});
  } finally { await server?.stop(); }
});

test('a rejected refresh is recorded and stops the bridge', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'fw-dead-seat-'));
  process.env.FLYWHEEL_SUBSCRIPTIONS_DIR = root;
  delete require.cache[require.resolve('../desktop/subscriptions/headless')];
  const headless = require('../desktop/subscriptions/headless');
  const native = global.fetch, grants = [];
  let grantStatus = 400, responses = 200;
  const listening = new Set(process.listeners('SIGTERM'));
  global.fetch = async (url, options = {}) => {
    if (String(url).startsWith('http://127.0.0.1:')) return native(url, options);  // the bridge under test
    if (url.endsWith('/oauth/token')) {
      grants.push(new URLSearchParams(options.body));
      return grantStatus === 200 ? grantReply(grants.length) : new Response(
        '{"error":"invalid_grant","error_description":"synthetic-refresh token was already used"}',
        {status:400, headers:{'Content-Type':'application/json'}});
    }
    if (url.endsWith('/models')) return catalogReply();
    if (url.endsWith('/responses')) return responses === 401 ? new Response('{}', {status:401}) : sseReply('ok');
    throw new Error('unexpected ' + url);
  };
  const dir = headless.accountDir('a1');
  const marker = path.join(dir, 'session.json'), lock = path.join(dir, 'serve.lock'), descriptor = path.join(dir, 'chatgpt.json');
  const writeCredential = expiry => fs.writeFile(path.join(dir, 'credential.json'), JSON.stringify({
    scope:'resource.invoke chatgpt.tokens.use.direct', access:'synthetic-access-0', refresh:'synthetic-refresh-0',
    expiry, client:'oaiapp_1', subject:'subject-one'}), {mode:0o600});
  // Runs serve in this process until it exits, handing the caller the descriptor once the bridge is up.
  async function serving(poke) {
    await fs.rm(descriptor, {force:true});
    const running = headless.serve('a1', 'fixture');
    running.catch(() => {});
    let record;
    for (let i = 0; !record && i < 400; i++) {
      record = await fs.readFile(descriptor, 'utf8').then(JSON.parse, () => null);
      if (!record) await new Promise(resolve => setTimeout(resolve, 5));
    }
    assert.ok(record, 'serve wrote its descriptor');
    const res = await poke('http://127.0.0.1:' + record.port + '/chatgpt/', {Authorization:'Bearer ' + record.token});
    return {res, running};
  }
  const signInLine = /^Account "a1" needs a new sign-in: run `node headless\.js start a1`, then `node headless\.js finish a1`\.$/;
  try {
    await fs.mkdir(dir, {recursive:true, mode:0o700});
    await writeCredential(Date.now() + 3600000);
    // The grant is refused: the helper rejects and leaves a private, durable marker without any token in it.
    await assert.rejects(headless.refreshFor('a1'), {status:400, needsLogin:true});
    const session = JSON.parse(await fs.readFile(marker, 'utf8'));
    assert.deepEqual(Object.keys(session).sort(), ['at', 'needs_login', 'reason']);
    assert.equal(session.needs_login, true);
    assert.equal(session.reason, 'status 400, invalid_grant');
    assert.ok(Number.isFinite(Date.parse(session.at)));
    if (process.platform !== 'win32')  // Windows reports a synthetic mode; access is ACL-based
      assert.equal((await fs.stat(marker)).mode & 0o777, 0o600);
    assert.doesNotMatch(await fs.readFile(marker, 'utf8'), /synthetic/);
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});
    // serve refuses a dead seat, after the lock, with one line naming the sign-in commands.
    await assert.rejects(headless.serve('a1'), {message:signInLine});
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});
    // A second process cannot refresh an account that is being served.
    await fs.writeFile(lock, String(process.pid), {mode:0o600});
    await assert.rejects(headless.refreshFor('a1'), /already served by process/);
    await fs.rm(lock);
    // A good grant clears the marker and rotates the stored credential.
    grantStatus = 200;
    assert.deepEqual(Object.keys(await headless.refreshFor('a1')).sort(), ['expires_in', 'expiry']);
    await assert.rejects(fs.stat(marker), {code:'ENOENT'});
    assert.equal(JSON.parse(await fs.readFile(path.join(dir, 'credential.json'), 'utf8')).refresh, 'synthetic-refresh-' + grants.length);
    if (process.platform !== 'win32')  // Windows reports a synthetic mode; access is ACL-based
      assert.equal((await fs.stat(path.join(dir, 'credential.json'))).mode & 0o777, 0o600);

    // Serving: the route refreshes inside the lock holder, and a rejection stops the bridge with exit status.
    let {res, running} = await serving((base, auth) => fetch(base + 'refresh', {method:'POST', headers:auth}));
    assert.equal(res.status, 200);
    assert.deepEqual(Object.keys(await res.json()).sort(), ['expires_in', 'expiry', 'refreshed']);
    await assert.rejects(fs.stat(marker), {code:'ENOENT'});
    grantStatus = 400;
    const {token} = JSON.parse(await fs.readFile(descriptor, 'utf8'));
    res = await fetch(res.url, {method:'POST', headers:{Authorization:'Bearer ' + token}});
    assert.equal(res.status, 401);
    assert.equal((await res.json()).error.code, 'needs_login');
    await assert.rejects(running, {message:signInLine});
    assert.equal(JSON.parse(await fs.readFile(marker, 'utf8')).needs_login, true);
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});

    // The same holds when the rejected refresh comes from a completion's 401 retry.
    grantStatus = 200;
    await headless.refreshFor('a1');
    responses = 401;
    ({res, running} = await serving(async (base, auth) => {
      grantStatus = 400;
      return fetch(base + 'v1/chat/completions', {method:'POST', headers:auth, body:JSON.stringify(body)});
    }));
    assert.equal(res.status, 400);
    await res.text();
    await assert.rejects(running, {message:signInLine});
    assert.equal(JSON.parse(await fs.readFile(marker, 'utf8')).needs_login, true);

    // An expired credential whose refresh is refused costs one grant at startup, not two, and is recorded.
    await fs.rm(marker);
    await writeCredential(Date.now() - 1000);
    const before = grants.length;
    await assert.rejects(headless.serve('a1', 'fixture'), {message:signInLine});
    assert.equal(grants.length, before + 1);
    assert.equal(JSON.parse(await fs.readFile(marker, 'utf8')).needs_login, true);
    await assert.rejects(fs.stat(lock), {code:'ENOENT'});
  } finally {
    // A serve still running after a failed assertion is ended through its own SIGTERM listener.
    for (const listener of process.listeners('SIGTERM')) if (!listening.has(listener)) listener();
    global.fetch = native;
    delete process.env.FLYWHEEL_SUBSCRIPTIONS_DIR;
    await fs.rm(root, {recursive:true, force:true});
  }
});

test('two 401s in flight share one refresh', async t => {
  const native = global.fetch;
  for (const staggered of [false, true]) {
    const {ctx} = await seat(t);
    const grants = [], browser = [], bearers = [];
    let granted, arrivals = 0;
    const grantDone = new Promise(resolve => { granted = resolve; });
    global.fetch = async (url, options = {}) => {
      if (url.endsWith('/oauth/token')) {
        grants.push(new URLSearchParams(options.body));
        setImmediate(granted);
        return grantReply(grants.length);
      }
      if (url.endsWith('/models')) return catalogReply();
      const bearer = options.headers.Authorization, order = arrivals++;
      bearers.push(bearer);
      if (bearer !== 'Bearer synthetic-access-0') return sseReply('ok');
      // Staggered: the second request's 401 lands only after the first one's refresh has finished.
      if (staggered && order === 1) { await grantDone; await new Promise(resolve => setTimeout(resolve, 20)); }
      return new Response('{}', {status:401});
    };
    try {
      const connection = await connect(ctx, noBrowser(browser));
      const results = await Promise.all([1, 2].map(() => connection.complete(body, new AbortController().signal)));
      assert.deepEqual(results.map(r => r.content), ['ok', 'ok'], 'staggered=' + staggered);
      assert.equal(grants.length, 1, 'one grant, staggered=' + staggered);
      assert.deepEqual(bearers.slice(0, 2), ['Bearer synthetic-access-0', 'Bearer synthetic-access-0']);
      assert.deepEqual(bearers.slice(2), ['Bearer synthetic-access-1', 'Bearer synthetic-access-1']);
      assert.deepEqual(browser, []);
    } finally { global.fetch = native; }
  }
});
