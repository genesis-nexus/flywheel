import {createInterface} from 'node:readline/promises';

export async function selectModel(catalog, preferred, auto) {
  // Copilot IDs are bare. Configured providers use provider/model IDs and can also omit metadata.
  const copilot = catalog.filter(model => model.provider
    ? model.provider.kind === 'copilot'
    : !model.id.includes('/'));
  // The SDK can advertise Fusion through Auto routing metadata instead of a separate model.
  const autoModel = copilot.find(model => model.id === 'auto');
  const standardAvailable = auto?.tiers.some(tier => tier.fusionTier === 'standard' && tier.status.enabled &&
    (preferred === 'fusion' || tier.status.pickerVisible !== false));
  const otherProvider = auto?.providerId && catalog.some(model =>
    model.provider?.id === auto.providerId && model.provider.kind !== 'copilot');
  const providerMatches = !otherProvider && (!auto?.providerId || !autoModel?.provider || autoModel.provider.id === auto.providerId);
  const allowFusion = autoModel?.policy?.state !== 'disabled' && providerMatches && (standardAvailable ?? true);
  if (allowFusion && !copilot.some(model => model.id === 'fusion') &&
      (standardAvailable || (autoModel && preferred === 'fusion'))) {
    copilot.push({id:'fusion', name:'GitHub Copilot Fusion (Standard)'});
  }
  if (!copilot.length) {
    const message = catalog.length
      ? 'The CLI catalog contains only models from other providers.'
      : 'The CLI returned an empty model catalog.';
    throw new Error(message + ' Open Copilot CLI and run /model to check model access for the signed-in GitHub account.');
  }
  const models = copilot.filter(model => model.policy?.state !== 'disabled' && (model.id !== 'fusion' || allowFusion));
  if (preferred === 'fusion' && !models.some(model => model.id === 'fusion')) {
    throw new Error('Copilot Fusion Standard is unavailable. Open Copilot CLI and check the Fusion effort levels in /model.');
  }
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
