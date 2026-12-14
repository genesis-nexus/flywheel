const {messageText} = require('./bridge');
const {desktopProbeDir, probeEnabled, recordNames} = require('./chatgpt');

function copilotComplete(vscode, model, probeDir) {
  const {LanguageModelChatMessage: Msg, LanguageModelTextPart: Text,
    LanguageModelToolCallPart: Call, LanguageModelToolResultPart: Result} = vscode;
  return async (body, signal) => {
    const cancel = new vscode.CancellationTokenSource();
    const abort = () => cancel.cancel();
    signal.addEventListener('abort', abort, {once:true});
    if (signal.aborted) cancel.cancel();
    try {
      const messages = body.messages.map(m => {
        const text = messageText(m.content);
        if (m.role === 'assistant') {
          const parts = text ? [new Text(text)] : [];
          for (const call of m.tool_calls || [])
            parts.push(new Call(call.id, call.function.name, JSON.parse(call.function.arguments)));
          return Msg.Assistant(parts);
        }
        if (m.role === 'tool') return Msg.User([new Result(m.tool_call_id, [new Text(text)])]);
        // The public VS Code LM API provides User and Assistant roles.
        return Msg.User(['system','developer'].includes(m.role) ? 'Hermes instructions:\n' + text : text);
      });
      const tools = (body.tools || []).map(({function:f}) => ({
        name:f.name, description:f.description || f.name, inputSchema:f.parameters || {type:'object'}
      }));
      const response = await model.sendRequest(messages, tools.length ? {tools} : {}, cancel.token);
      if (probeEnabled()) {
        try {
          await recordNames(probeDir || desktopProbeDir(), 'copilot', () =>
            Object.getOwnPropertyNames(response).filter(name => name !== 'stream' && name !== 'text'));
        } catch { /* Diagnostics must not interfere with the response stream. */ }
      }
      const calls = [];
      let content = '';
      for await (const part of response.stream) {
        if (part instanceof Text) content += part.value;
        if (part instanceof Call) calls.push({id:part.callId, type:'function',
          function:{name:part.name, arguments:JSON.stringify(part.input)}});
      }
      if (!content && !calls.length) throw new Error('Empty Copilot response');
      return {role:'assistant', content:content || null, ...(calls.length && {tool_calls:calls})};
    } catch (err) {
      if (err.code === 'NoPermissions') throw Object.assign(new Error('Permission denied'), {status:403});
      throw err;
    } finally {
      signal.removeEventListener('abort', abort);
      cancel.dispose();
    }
  };
}
module.exports = {copilotComplete};
