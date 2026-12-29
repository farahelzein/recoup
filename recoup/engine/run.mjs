// Recoup's investigator, run by Omega. Python starts this file once for each check and talks to it in JSON lines.
//
// Omega owns the agent loop, the calls to Claude and the saved conversation. Every tool call goes back to Python, where
// the proof gate decides. If this process is killed at any moment, starting it again on the same store makes Omega carry
// on after the last tool turn it saved.
import { enableCompileCache } from "node:module";
import { createInterface } from "node:readline";

enableCompileCache();
const {
  AnthropicMessagesProvider, DurableRunController, DurableRunWorker, FileDurableRunStore, createOmega,
  createRetryingModelProvider, tool
} = await import("@future-agi/omega-core");

const say = (message) => process.stdout.write(JSON.stringify(message) + "\n");
const waiting = new Map();
let begin;
const started = new Promise((resolve) => { begin = resolve; });
const input = createInterface({ input: process.stdin });
input.on("line", (line) => {
  const message = JSON.parse(line);
  if (message.job) begin(message.job);
  else waiting.get(message.id)?.(message.text);
});
input.on("close", () => process.exit(0)); // Python is gone, so nothing may go on without the proof gate

const job = await started;

// Omega sends a tool's text as a JSON string. Recoup's agent has to copy rows exactly, so it gets the text itself.
const plain = (text) => {
  if (!text.startsWith('"')) return text;
  try { return JSON.parse(text); } catch { return text; }
};
const claudeFetch = (url, init) => {
  const body = JSON.parse(init.body);
  for (const message of body.messages) {
    for (const block of Array.isArray(message.content) ? message.content : []) {
      if (block.type === "tool_result" && typeof block.content === "string") block.content = plain(block.content);
    }
  }
  return fetch(url, { ...init, body: JSON.stringify(body) });
};

const claude = new AnthropicMessagesProvider({
  id: "claude",
  model: job.model,
  authMode: "apiKey",
  token: async () => process.env.ANTHROPIC_API_KEY ?? "",
  ...(job.baseUrl ? { baseUrl: job.baseUrl } : {}),
  thinkingEffort: job.effort,
  maxTokens: 32000,
  promptCacheTtl: "5m",
  serverTools: false, // the agent may only use Recoup's own tools
  toolSearch: false,
  contextManagement: false,
  citations: false,
  fetch: claudeFetch
});
const retrying = createRetryingModelProvider(claude);
const stream = retrying.stream.bind(retrying);
retrying.generate = undefined; // one way in, so that no call to Claude goes untraced
retrying.stream = async function* (request) {
  const from = Date.now();
  try {
    for await (const event of stream(request)) {
      if (event.kind === "model.stream.failed") throw new Error(event.error?.message ?? event.error ?? "The call to Claude failed.");
      if (event.kind === "model.stream.completed") report(event.response, request, Date.now() - from);
      yield event;
    }
  } catch (error) {
    // Do not let Omega mark the run as failed: Python stops this process, and "Continue" picks the run up where it is.
    say({ failed: String(error?.message ?? error).slice(0, 500) });
    await new Promise(() => {});
  }
};
const report = (reply, request, ms) => say({ model: {
  ms, input: request.messages.at(-1)?.content, name: reply.raw?.model ?? job.model,
  text: typeof reply.content === "string" ? reply.content : "", usage: reply.raw?.usage ?? {},
  calls: (reply.toolCalls ?? []).map((c) => ({ tool: c.name, input: c.arguments })),
  declined: reply.decline?.kind ?? reply.truncation?.kind ?? ""
} });

let asked = 0;
const READS = new Set(["list_documents", "read_document", "search_documents", "recall_rulings"]);
const tools = job.tools.map((spec) => tool({
  name: spec.name,
  description: spec.description,
  inputSchema: spec.input_schema,
  annotations: { idempotent: true, readOnly: READS.has(spec.name) },
  execute: ({ callId, ...args }) => new Promise((resolve) => { // Omega adds its own callId to the input
    const id = ++asked;
    waiting.set(id, (text) => { waiting.delete(id); resolve(text); });
    say({ tool: { id, name: spec.name, input: args } });
  })
}));

// Omega's tool journal refuses to repeat a call that was cut off, because it cannot know whether the call took effect.
// Python does know: it saves every verdict before it answers, and recognises it when it is submitted again.
const app = createOmega({ providers: [retrying], tools, unboundedTurns: true, journal: false });
const store = new FileDurableRunStore(job.store);
const controller = new DurableRunController({ runtime: app.runtime, store });
const open = (await store.list()).filter((run) => run.status === "running" || run.status === "queued");
if (!open.length) {
  await controller.submit(
    { id: "investigator", name: "Investigator", instructions: job.instructions, model: "claude", tools: tools.map((t) => t.name) },
    { input: job.task }
  );
}
say({ begun: { resumed: open.some((run) => run.status === "running") } });
// One store belongs to one check, and Python never runs two engines on it, so a run marked "running" was interrupted.
await new DurableRunWorker({ controller, workerId: `recoup-${process.pid}`, recoverStaleAfterMs: 0, maxRuns: 1 }).run();
const last = (await store.list()).at(-1);
say({ end: { status: last.status, error: last.error ? String(last.error.message ?? last.error).slice(0, 500) : "" } });
process.exit(0);
