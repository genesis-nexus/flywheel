import {randomUUID} from 'node:crypto';
import desktop from '../subscriptions/bridge.js';

// The CLI returns the next assistant message. Only Hermes executes file tools.
export async function complete(client, model, directory, body, signal) {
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
  try {
    signal.throwIfAborted();
    const request = {prompt:JSON.stringify({messages:history, tools})};
    // Some Fusion routes reject the SDK response format before inference.
    if (!fusion) request.responseSchema = responseSchema;
    const result = await session.sendAndWait(request, 140000);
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
    try { await session.disconnect(); } finally { await client.deleteSession(session.sessionId); }
  }
}
