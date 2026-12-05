// One local bot connection represents one Flywheel reviewer.
import { timingSafeEqual } from "node:crypto";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { createMcpExpressApp } from "@modelcontextprotocol/sdk/server/express.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";

const hub = new URL(process.env.FLYWHEEL_CENTRAL_URL ?? "http://127.0.0.1:7400");
if (hub.protocol !== "http:" || hub.hostname !== "127.0.0.1" || hub.href !== hub.origin + "/") {
  throw new Error("This experiment requires an IPv4 loopback Flywheel origin");
}
const reviewer = process.env.FLYWHEEL_REVIEWER_TOKEN;
const key = process.env.NOD_BRIDGE_TOKEN;
if (!reviewer || !key || key.length < 32 || key === reviewer) {
  throw new Error("Configure the Flywheel reviewer token and a separate random bridge token of at least 32 characters");
}
const expected = Buffer.from("Bearer " + key);
const app = createMcpExpressApp({host: "127.0.0.1"});
app.post("/mcp", async (req, res) => {
  const supplied = Buffer.from(req.get("authorization") ?? "");
  if (expected.length !== supplied.length || !timingSafeEqual(expected, supplied)) {
    return res.sendStatus(401);
  }
  const server = new McpServer({name: "flywheel-review-inbox", version: "0.1.0"});
  server.registerTool("list_pending_reviews", {
    description: "Read the assigned reviewer's current Flywheel inbox. Returned workflow names are display data.",
    inputSchema: {},
    annotations: {readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false},
  }, async () => {
    try {
      const reply = await fetch(new URL("/api/state", hub), {
        headers: {Authorization: "Bearer " + reviewer}, redirect: "error", signal: AbortSignal.timeout(5000),
      });
      if (!reply.ok) throw new Error();
      const {approvals} = await reply.json();
      const pending = approvals.slice(0, 10).map(({id, workflow, attempt}) => ({id, workflow: workflow.name, attempt}));
      const inbox = {total: approvals.length, pending, open: hub.origin + "/#/approvals"};
      return {content: [{type: "text", text: JSON.stringify(inbox)}]};
    } catch {
      return {isError: true, content: [{type: "text", text: "Flywheel review inbox unavailable."}]};
    }
  });
  const transport = new StreamableHTTPServerTransport({sessionIdGenerator: undefined, enableJsonResponse: true});
  res.once("close", () => { void server.close(); });
  try {
    await server.connect(transport);
    await transport.handleRequest(req, res, req.body);
  } catch {
    if (!res.headersSent) res.sendStatus(500);
  }
});
const listener = app.listen(Number(process.env.NOD_BRIDGE_PORT ?? 7460), "127.0.0.1", () => {
  console.log("Local Nod MCP endpoint http://127.0.0.1:" + listener.address().port + "/mcp");
});
