// Embedded in the trusted worker. Only the verified module executes as guest code.
import { readFileSync, statSync } from "node:fs";
import { createHash } from "node:crypto";

const [path, digest, phase] = process.argv.slice(1);
try {
  if (!["prepare", "finish"].includes(phase) || statSync(path).size > 1024 * 1024) throw Error();
  const bytes = readFileSync(path);
  if (createHash("sha256").update(bytes).digest("hex") !== digest) throw Error();
  const program = new WebAssembly.Module(bytes);
  if (WebAssembly.Module.imports(program).length) throw Error();
  const guest = new WebAssembly.Instance(program, Object.create(null)).exports;
  const chunks = [];
  let length = 0;
  for await (const chunk of process.stdin) {
    length += chunk.length;
    if (length > 120000) throw Error();
    chunks.push(chunk);
  }
  const input = Buffer.concat(chunks, length);
  if (!(guest.memory instanceof WebAssembly.Memory) || input.length > 120000 ||
      guest.memory.buffer.byteLength < input.length) throw Error();
  new Uint8Array(guest.memory.buffer).set(input);
  const size = guest[phase](input.length);
  if (!Number.isInteger(size) || size < 1 || size > 32000 || size > guest.memory.buffer.byteLength) throw Error();
  const result = new TextDecoder("utf-8", { fatal: true }).decode(new Uint8Array(guest.memory.buffer, 0, size));
  process.stdout.write(result);
} catch {
  process.exitCode = 1;
}
