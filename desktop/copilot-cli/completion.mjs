import {randomUUID} from 'node:crypto';
import desktop from '../subscriptions/bridge.js';
import probe from '../subscriptions/chatgpt.js';

// Inspect only usage/quota fields on the event envelope or SDK data object.
// Don't serialize the event, read getters, or descend into arbitrary payloads.
function collectUsageNames(event, names) {
  if (!event || typeof event !== 'object') return;
  const data = Object.getOwnPropertyDescriptor(event, 'data')?.value;
  const type = Object.getOwnPropertyDescriptor(event, 'type')?.value;
  if (data && typeof data === 'object' && !Array.isArray(data) &&
      typeof type === 'string' && /usage|quota/i.test(type)) {
    for (const name of Object.keys(data)) names.add(name);
  }
  for (const object of [event, data]) {
    if (!object || typeof object !== 'object') continue;
    for (const key of Object.keys(object)) {
      if (!/usage|quota/i.test(key)) continue;
      const field = Object.getOwnPropertyDescriptor(object, key)?.value;
      names.add(key);
      if (field && typeof field === 'object' && !Array.isArray(field)) {
        for (const name of Object.keys(field)) names.add(key + '.' + name);
      }
    }
  }
}

// The CLI returns the next assistant message. Only Hermes executes file tools.
export async function complete(client, model, directory, body, signal, probeDir) {
  const instructions = [];
  const history = [];
  for (const message of body.messages) {
    if (['system', 'developer'].includes(message.role)) instructions.push(desktop.messageText(message.content));
    else history.push(message);
  }
  const tools = (body.tools || []).map(tool => tool.function);
  const names = tools.map(tool => tool.name);
  const responseSchema = {
    type:'object', additionalProperties:false, required:['content','calls'],
    properties:{
      content:{type:'string'},
      calls:{type:'array', items:{type:'object', additionalProperties:false, required:['name','arguments'],
        properties:{name:names.length ? {type:'string',enum:names} : {type:'string'}, arguments:{type:'string'}}}}
    }
  };
  const fusion = model === 'fusion';
  const session = await client.createSession({
    model, workingDirectory:directory, tools:{availableTools:[]}, state:{infiniteSessions:{enabled:false}},
    ...(fusion ? {github:{capi:{fusionTier:'standard'}}} : {policy:{allowedModels:[model]}}),
    enableConfigDiscovery:false,
    permissions:{onRequest:() => ({kind:'denied-interactively-by-user'})},
    systemMessage:{mode:'replace', content:[...instructions,
      'Produce the next assistant message in the supplied conversation. Return content and calls. ' +
      'For a tool call use an offered tool name and its arguments encoded as a JSON object string. ' +
      'Use an empty calls array for a final response. Hermes will execute the requested tools.',
      ...(fusion ? ['Return only a JSON object matching this schema: ' + JSON.stringify(responseSchema)] : [])].join('\n\n')}
  });
  const abort = () => { session.abort().catch(() => {}); };
  signal.addEventListener('abort', abort, {once:true});
  const usageNames = probe.probeEnabled() ? new Set() : null;
  const observe = event => {
    try { collectUsageNames(event, usageNames); } catch { /* Ignore SDK probe failures. */ }
  };
  let unsubscribe, receivedReply = false;
  try {
    signal.throwIfAborted();
    if (usageNames) {
      try { unsubscribe = session.on?.(observe); } catch { /* Diagnostics are optional. */ }
    }
    const request = {prompt:JSON.stringify({messages:history, tools})};
    // Some Fusion routes reject the SDK response format before inference.
    if (!fusion) request.responseSchema = responseSchema;
    const result = await session.sendAndWait(request, 140000);
    receivedReply = true;
    if (usageNames) observe(result);
    signal.throwIfAborted();
    const message = JSON.parse(result.data.content);
    if (typeof message.content !== 'string' || !Array.isArray(message.calls)) throw new Error('Invalid CLI response');
    const calls = message.calls.map(call => {
      if (!names.includes(call.name) || typeof call.arguments !== 'string') throw new Error('Unknown tool');
      const args = JSON.parse(call.arguments);
      if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('Invalid tool arguments');
      return {id:randomUUID(), type:'function', function:{name:call.name, arguments:call.arguments}};
    });
    return {role:'assistant', content:message.content, ...(calls.length ? {tool_calls:calls} : {})};
  } finally {
    signal.removeEventListener('abort', abort);
    try { unsubscribe?.(); } catch { /* Diagnostics are optional. */ }
    if (usageNames && (usageNames.size || receivedReply)) {
      try { await probe.recordNames(probeDir || probe.desktopProbeDir(), 'copilot-cli', () => usageNames); }
      catch { /* Diagnostics must not affect completion or cleanup. */ }
    }
    try { await session.disconnect(); } finally { await client.deleteSession(session.sessionId); }
  }
}
