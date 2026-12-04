import {createInterface} from 'node:readline/promises';

export async function selectModel(catalog, preferred) {
  // Copilot IDs are bare. Configured providers use provider/model IDs and can also omit metadata.
  const copilot = catalog.filter(model => model.provider
    ? model.provider.kind === 'copilot'
    : !model.id.includes('/'));
  if (!copilot.length) {
    const message = catalog.length
      ? 'The CLI catalog contains only models from other providers.'
      : 'The CLI returned an empty model catalog.';
    throw new Error(message + ' Open Copilot CLI and run /model to check model access for the signed-in GitHub account.');
  }
  const models = copilot.filter(model => model.policy?.state !== 'disabled');
  if (!models.length) {
    throw new Error('All GitHub Copilot models in the CLI catalog are disabled by policy. Check model access with your Copilot administrator.');
  }
  if (preferred) {
    if (!models.some(m => m.id === preferred)) throw new Error('The selected model is unavailable. Choose one of: ' + models.map(m=>m.id).join(', '));
    return preferred;
  }
  if (models.length === 1) return models[0].id;
  if (!process.stdin.isTTY) throw new Error('Pass --copilot-cli MODEL. Available models: ' + models.map(m=>m.id).join(', '));
  models.forEach((model,index) => console.error((index+1) + '. ' + model.name + ' (' + model.id + ')'));
  const terminal = createInterface({input:process.stdin,output:process.stderr});
  try {
    const choice = await terminal.question('Copilot model for this worker [1]: ');
    const selected = models[Number(choice.trim() || 1)-1];
    if (!selected) throw new Error('Choose a listed model number.');
    return selected.id;
  } finally { terminal.close(); }
}
