import {mkdtemp, readFile, rm} from 'node:fs/promises';
import {homedir, tmpdir} from 'node:os';
import path from 'node:path';
import {selectModel} from './models.mjs';
import desktop from '../subscriptions/bridge.js';
import {complete} from './completion.mjs';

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
    const catalog = await client.rpc.models.list({});
    const model = await selectModel(catalog.models, process.argv[2], catalog.auto);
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
