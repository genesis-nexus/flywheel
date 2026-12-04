import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {homedir, tmpdir} from 'node:os';
import path from 'node:path';
import {createInterface} from 'node:readline/promises';
import desktop from '../subscriptions/bridge.js';
import {complete} from './completion.mjs';

async function selectModel(models, preferred) {
  if (!models.length) throw new Error('Your account has no available GitHub Copilot models.');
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

async function main() {
  // Earlier launcher versions installed the SDK without its platform runtime.
  const manifest = JSON.parse(await readFile(new URL('./package.json', import.meta.url), 'utf8'));
  let installed;
  try {
    installed = JSON.parse(await readFile(new URL('./node_modules/@microsoft/copilot-sdk/package.json', import.meta.url), 'utf8'));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  if (installed?.version !== manifest.dependencies['@microsoft/copilot-sdk']) {
    return 'install-runtime';
  }
  const {CopilotClient, RuntimeConnection} = await import('@microsoft/copilot-sdk');
  const directory = await mkdtemp(path.join(tmpdir(), 'flywheel-copilot-'));
  const client = new CopilotClient({mode:'empty', github:{useLoggedInUser:true},
    runtime:RuntimeConnection.forSpawnedStdio({workingDirectory:directory,
      baseDirectory:process.env.COPILOT_HOME || path.join(homedir(), '.copilot')})});
  let connection;
  const stopped = new Promise(resolve => {
    process.once('SIGINT', resolve);
    process.once('SIGTERM', resolve);
  });
  try {
    try {
      await client.start();
    } catch (error) {
      if (!/Could not resolve @microsoft\/copilot-sdk-|is missing required Copilot CLI runtime files/.test(error.message)) throw error;
      return 'install-runtime';
    }
    const auth = await client.getAuthStatus();
    if (!auth.isAuthenticated) throw new Error('Run copilot login, then start Flywheel again with --copilot-cli.');
    const models = (await client.listModels()).filter(m=>m.provider?.kind==='copilot' && m.policy?.state!=='disabled');
    const model = await selectModel(models, process.argv[2]);
    connection = await desktop.listen(path.join(homedir(), '.flywheel-subscriptions'), 'copilot-cli', model,
      (body, signal) => complete(client, model, directory, body, signal));
    console.error('Copilot CLI connected · ' + model);
    process.stdout.write('ready\n');
    await stopped;
  } finally {
    try { if (connection) await connection.stop(); }
    finally { try { await client.stop(); } finally { await rm(directory, {recursive:true,force:true}); } }
  }
}

main().then(status => { if (status) process.stdout.write(status + '\n'); })
  .catch(error => { console.error(error.message); process.exitCode = 1; });
