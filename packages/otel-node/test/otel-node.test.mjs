// Tests for the Grafana gate, deterministic instrumentation and --ai.
// Run with `npm test` (builds first). Never calls an LLM API: only the
// deterministic (--legacy) paths and generated runtime helpers are exercised.

import { test, before } from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = path.dirname(fileURLToPath(import.meta.url));
const packageDir = path.resolve(here, "..");
const cli = path.join(packageDir, "dist", "cli.js");
const fixturesDir = path.join(here, "fixtures");
// Copies live under the package so generated code resolves @opentelemetry/api
// and @anthropic-ai/sdk from this package's node_modules.
const tmpRoot = path.join(here, ".tmp");

let copyCounter = 0;

function copyFixture(name) {
  copyCounter++;
  const dest = path.join(tmpRoot, `${name}-${process.pid}-${copyCounter}`);
  fs.cpSync(path.join(fixturesDir, name), dest, { recursive: true });
  return dest;
}

function runCli(args) {
  const env = { ...process.env };
  delete env.ANTHROPIC_API_KEY;
  delete env.ROCKETGRAPH_API_KEY;
  const result = spawnSync(process.execPath, [cli, ...args], { encoding: "utf-8", env });
  return { status: result.status, stdout: result.stdout + result.stderr };
}

function snapshot(dir) {
  const files = {};
  const walk = (current) => {
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) walk(full);
      else files[path.relative(dir, full)] = fs.readFileSync(full, "utf-8");
    }
  };
  walk(dir);
  return files;
}

function read(dir, rel) {
  return fs.readFileSync(path.join(dir, rel), "utf-8");
}

function nodeCheck(file) {
  const result = spawnSync(process.execPath, ["--check", file], { encoding: "utf-8" });
  assert.equal(result.status, 0, `node --check ${file} failed:\n${result.stderr}`);
}

before(() => {
  fs.rmSync(tmpRoot, { recursive: true, force: true });
  fs.mkdirSync(tmpRoot, { recursive: true });
  assert.ok(fs.existsSync(cli), "dist/cli.js missing: run `npm run build` first");
});

// ── Grafana gate ────────────────────────────────────────────────────────────

test("detect: Grafana LGTM repo passes the gate with evidence and an Alloy exporter", () => {
  const dir = copyFixture("grafana-app");
  const { status, stdout } = runCli(["detect", "--dir", dir]);
  assert.equal(status, 0, stdout);
  const info = JSON.parse(stdout);

  assert.equal(info.grafana.isGrafana, true);
  assert.ok(info.grafana.score >= info.grafana.threshold);
  const signals = info.grafana.evidence.map((e) => e.signal);
  assert.ok(signals.includes("compose-image"));
  assert.ok(signals.includes("alloy-config"));
  assert.ok(signals.includes("grafana-provisioning"));
  assert.ok(signals.includes("env-var-names"));
  assert.ok(info.grafana.evidence.some((e) => e.detail.startsWith("grafana/alloy")));
  assert.equal(info.grafana.exporter.kind, "alloy");
  assert.equal(info.grafana.exporter.endpoint, "http://alloy:4318");
  assert.equal(info.grafana.exporter.protocol, "http/protobuf");
  assert.ok(info.grafana.checked.length >= 6);
  assert.deepEqual(info.aiSdks.map((s) => s.pkg), ["@anthropic-ai/sdk"]);
});

test("detect: repo without Grafana fails the gate (Prometheus alone does not count)", () => {
  const dir = copyFixture("plain-app");
  const { status, stdout } = runCli(["detect", "--dir", dir]);
  assert.equal(status, 0, stdout);
  const info = JSON.parse(stdout);
  assert.equal(info.grafana.isGrafana, false);
  assert.equal(info.grafana.score, 0);
  assert.equal(info.grafana.exporter, null);
});

test("detect: Grafana Cloud endpoint gives basic auth placeholders and never leaks credentials", () => {
  const dir = copyFixture("plain-app");
  fs.writeFileSync(
    path.join(dir, ".env.example"),
    "OTEL_EXPORTER_OTLP_ENDPOINT=https://123:secret-token@otlp-gateway-prod-eu-west-2.grafana.net/otlp\nGRAFANA_CLOUD_INSTANCE_ID=\nGRAFANA_CLOUD_API_KEY=\n"
  );
  const { stdout } = runCli(["detect", "--dir", dir]);
  const info = JSON.parse(stdout);
  assert.equal(info.grafana.isGrafana, true);
  assert.equal(info.grafana.exporter.kind, "grafana-cloud");
  assert.equal(info.grafana.exporter.endpoint, "https://otlp-gateway-prod-eu-west-2.grafana.net/otlp");
  assert.deepEqual(info.grafana.exporter.authEnvVars, ["GRAFANA_CLOUD_INSTANCE_ID", "GRAFANA_CLOUD_API_KEY"]);
  assert.ok(!stdout.includes("secret-token"), "credentials from the URL must not appear in output");
});

test("gate: init and instrument refuse a non-Grafana repo, exit non-zero and write nothing", () => {
  const dir = copyFixture("plain-app");
  const before = snapshot(dir);

  const init = runCli(["init", "--legacy", "--skip-install", "--dir", dir]);
  assert.notEqual(init.status, 0);
  assert.match(init.stdout, /Not a Grafana stack/);
  assert.match(init.stdout, /Checked:/);
  assert.match(init.stdout, /docker-compose/);
  assert.match(init.stdout, /--force/);

  const instrument = runCli(["instrument", "--legacy", "--dir", dir]);
  assert.notEqual(instrument.status, 0);
  assert.match(instrument.stdout, /Not a Grafana stack/);

  assert.deepEqual(snapshot(dir), before);
});

test("gate: --force skips the gate; without --ai the OpenAI call is untouched", () => {
  const dir = copyFixture("plain-app");
  const result = runCli(["instrument", "--legacy", "--force", "--dir", dir]);
  assert.equal(result.status, 0, result.stdout);
  const index = read(dir, "src/index.js");
  assert.match(index, /rgotel\.route\("GET \/summary"/);
  assert.ok(!index.includes("rgai"), "AI code must not be touched without --ai");
  assert.ok(index.includes("await openai.chat.completions.create({"));
});

// ── init --legacy ───────────────────────────────────────────────────────────

test("init --legacy: writes an instrumentation file exporting to the detected Alloy endpoint", () => {
  const dir = copyFixture("grafana-app");
  const result = runCli(["init", "--legacy", "--skip-install", "--dir", dir]);
  assert.equal(result.status, 0, result.stdout);
  assert.match(result.stdout, /Grafana stack detected/);

  const file = path.join(dir, "src/instrumentation.js");
  const code = fs.readFileSync(file, "utf-8");
  assert.match(code, /OTEL_EXPORTER_OTLP_ENDPOINT \|\| "http:\/\/alloy:4318"/);
  assert.match(code, /require\("@opentelemetry\/exporter-trace-otlp-http"\)/);
  assert.match(code, /PgInstrumentation/);
  assert.ok(!code.includes("ROCKETGRAPH_API_KEY"));
  assert.ok(!/instrumentation-openai|traceloop/.test(code), "no AI instrumentations without --ai");
  nodeCheck(file);

  const envExample = read(dir, ".env.example");
  assert.match(envExample, /^OTEL_EXPORTER_OTLP_ENDPOINT=http:\/\/alloy:4318$/m);
  assert.match(envExample, /^OTEL_SERVICE_NAME=grafana-shop$/m);
  assert.ok(fs.existsSync(path.join(dir, ".env.example.bak")));
  assert.ok(!fs.existsSync(path.join(dir, ".env")), "never creates a real .env");

  const again = runCli(["init", "--legacy", "--skip-install", "--dir", dir]);
  assert.equal(again.status, 0, again.stdout);
  assert.match(again.stdout, /already up to date/);
  assert.equal(read(dir, ".env.example"), envExample, ".env.example unchanged on re-run");
});

test("init --legacy --ai: registers GenAI auto-instrumentation for OpenAI", () => {
  const dir = copyFixture("plain-app");
  const withAi = runCli(["init", "--legacy", "--skip-install", "--force", "--ai", "--dir", dir]);
  assert.equal(withAi.status, 0, withAi.stdout);
  const code = read(dir, "src/instrumentation.js");
  assert.match(code, /OpenAIInstrumentation/);
  assert.match(code, /@opentelemetry\/instrumentation-openai/);
  nodeCheck(path.join(dir, "src/instrumentation.js"));

  // The rgai helper then leaves OpenAI spans/metrics to that package.
  const instrument = runCli(["instrument", "--legacy", "--force", "--ai", "--dir", dir]);
  assert.equal(instrument.status, 0, instrument.stdout);
  assert.match(read(dir, "src/index.js"), /rgai\.chat\(\{ system: "openai", model: "gpt-4o-mini" \}, \(\) => openai\.chat\.completions\.create\(/);
  assert.match(read(dir, "src/rgai.js"), /const AUTO_SPANS = \["openai"\];/);
});

// ── instrument --legacy (no --ai) ───────────────────────────────────────────

test("instrument --legacy: spans at routes, outbound, DB transactions, jobs and error handlers; AI code untouched; idempotent", () => {
  const dir = copyFixture("grafana-app");
  const result = runCli(["instrument", "--legacy", "--dir", dir]);
  assert.equal(result.status, 0, result.stdout);

  const server = read(dir, "src/server.js");
  assert.match(server, /^const rgotel = require\("\.\/rgotel"\);/);
  assert.match(server, /app\.get\("\/orders\/:id", rgotel\.route\("GET \/orders\/:id", async \(req, res\) => \{/);
  assert.match(server, /rgotel\.route\("POST \/orders"/);
  assert.match(server, /await rgotel\.fetch\("https:\/\/api\.exchangerate\.example/);
  assert.match(server, /setInterval\(rgotel\.job\("interval db\.expireStaleCarts", db\.expireStaleCarts\), 60 \* 60 \* 1000\)/);
  assert.match(server, /app\.use\(rgotel\.errorHandler\(\(err, req, res, next\) => \{/);

  const db = read(dir, "src/db.js");
  assert.match(db, /rgotel\.txBegin\(client, "postgresql", \(\) => client\.query\("BEGIN"\)\)/);
  assert.match(db, /rgotel\.txEnd\(client, "commit", \(\) => client\.query\("COMMIT"\)\)/);
  assert.match(db, /rgotel\.txEnd\(client, "rollback", \(\) => client\.query\("ROLLBACK"\)\)/);

  // AI code untouched without --ai.
  assert.equal(read(dir, "src/agent.js"), read(path.join(fixturesDir, "grafana-app"), "src/agent.js"));
  assert.equal(read(dir, "src/tools.js"), read(path.join(fixturesDir, "grafana-app"), "src/tools.js"));
  assert.ok(!fs.existsSync(path.join(dir, "src/rgai.js")));

  // Backups and summary.
  assert.equal(read(dir, "src/server.js.bak"), read(path.join(fixturesDir, "grafana-app"), "src/server.js"));
  assert.ok(fs.existsSync(path.join(dir, "src/db.js.bak")));
  assert.match(result.stdout, /src\/server\.js/);
  assert.match(result.stdout, /L\d+\s+route\s+GET \/orders\/:id/);
  assert.match(result.stdout, /L\d+\s+db-transaction/);

  for (const file of ["src/server.js", "src/db.js", "src/rgotel.js"]) nodeCheck(path.join(dir, file));

  // Idempotent.
  const before = snapshot(dir);
  const again = runCli(["instrument", "--legacy", "--dir", dir]);
  assert.equal(again.status, 0, again.stdout);
  assert.match(again.stdout, /Nothing to change/);
  assert.deepEqual(snapshot(dir), before);
});

// ── instrument --legacy --ai ────────────────────────────────────────────────

test("instrument --legacy --ai: GenAI + agent instrumentation in the agent loop; idempotent", () => {
  const dir = copyFixture("grafana-app");
  runCli(["instrument", "--legacy", "--dir", dir]);
  const result = runCli(["instrument", "--legacy", "--ai", "--dir", dir]);
  assert.equal(result.status, 0, result.stdout);

  const agent = read(dir, "src/agent.js");
  assert.match(agent, /^const rgai = require\("\.\/rgai"\);/);
  assert.match(agent, /async function runTriageAgent\(ticket, client\) \{ return rgai\.agent\("runTriageAgent", async \(\) => \{/);
  assert.match(agent, /await rgai\.chat\(\{ system: "anthropic", model: MODEL \}, \(\) => anthropic\.messages\.create\(\{/);
  assert.match(agent, /await rgai\.tool\(block\.name, \(\) => runTool\(block\.name, block\.input\)\)/);
  assert.match(agent, /if \(rgai\.decision\(verdict\.confidence >= AUTO_RESOLVE_THRESHOLD, verdict\.confidence, true\)\)/);
  assert.match(agent, /\} rgai\.endReason\("max_iterations"\);/);
  nodeCheck(path.join(dir, "src/agent.js"));

  const rgai = read(dir, "src/rgai.js");
  for (const name of [
    "gen_ai.client.operation.duration",
    "gen_ai.client.token.usage",
    "agent.runs",
    "agent.run.duration",
    "agent.run.tokens",
    "agent.cost.usd",
    "agent.tool.calls",
    "agent.decisions",
    "agent.decision.confidence",
  ]) {
    assert.ok(rgai.includes(`"${name}"`), `rgai.js should create ${name}`);
  }
  nodeCheck(path.join(dir, "src/rgai.js"));
  assert.match(read(dir, "src/rgai-prices.js"), /PLACEHOLDER/);

  // tools.js has no LLM calls and stays as it was; server.js is not re-edited.
  assert.equal(read(dir, "src/tools.js"), read(path.join(fixturesDir, "grafana-app"), "src/tools.js"));
  assert.ok(!read(dir, "src/server.js").includes("rgai"));

  const before = snapshot(dir);
  const again = runCli(["instrument", "--legacy", "--ai", "--dir", dir]);
  assert.equal(again.status, 0, again.stdout);
  assert.match(again.stdout, /Nothing to change/);
  assert.deepEqual(snapshot(dir), before);
});

// ── Runtime: the instrumented agent really emits the telemetry ──────────────

test("runtime: instrumented agent emits GenAI spans and agent.* metrics with the right attributes", async () => {
  const dir = copyFixture("grafana-app");
  const result = runCli(["instrument", "--legacy", "--ai", "--dir", dir]);
  assert.equal(result.status, 0, result.stdout);

  const requireFromPackage = createRequire(path.join(packageDir, "package.json"));
  const api = requireFromPackage("@opentelemetry/api");
  const { MeterProvider, MetricReader } = requireFromPackage("@opentelemetry/sdk-metrics");
  const { NodeTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } = requireFromPackage("@opentelemetry/sdk-trace-node");

  class TestReader extends MetricReader {
    async onForceFlush() {}
    async onShutdown() {}
  }
  const reader = new TestReader();
  api.metrics.setGlobalMeterProvider(new MeterProvider({ readers: [reader] }));
  const spanExporter = new InMemorySpanExporter();
  const tracerProvider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(spanExporter)] });
  tracerProvider.register();

  const requireFromApp = createRequire(path.join(dir, "src", "agent.js"));
  const { runTriageAgent } = requireFromApp("./agent.js");
  const rgai = requireFromApp("./rgai.js");

  const usage = { input_tokens: 100, output_tokens: 20 };
  const model = "claude-sonnet-4-5-20250929";
  const toolUse = (input) => ({
    model,
    usage,
    stop_reason: "tool_use",
    content: [{ type: "tool_use", id: "t1", name: "lookup_order", input }],
  });
  const answer = (confidence, stopReason) => ({
    model,
    usage,
    stop_reason: stopReason || "end_turn",
    content: [{ type: "text", text: JSON.stringify({ action: "refund", confidence }) }],
  });
  const scripted = (responses) => {
    let i = 0;
    return {
      messages: {
        create: async () => {
          const next = responses[Math.min(i, responses.length - 1)];
          i++;
          if (next instanceof Error) throw next;
          return next;
        },
      },
    };
  };

  // completed, auto decision; tool ok + invalid_input + error
  const auto = await runTriageAgent(
    { text: "where is my order" },
    scripted([toolUse({ order_id: "A-1" }), toolUse({ order_id: 42 }), toolUse({ order_id: "A-9" }), answer(0.93)])
  );
  assert.equal(auto.decidedBy, "agent");
  // completed, human review
  const human = await runTriageAgent({ text: "?" }, scripted([answer(0.4)]));
  assert.equal(human.decidedBy, "human");
  // loop step cap
  await runTriageAgent({ text: "loop" }, scripted([toolUse({ order_id: "A-1" })]));
  // model hit its output limit
  await runTriageAgent({ text: "long" }, scripted([answer(0.9, "max_tokens")]));
  // errors
  await assert.rejects(runTriageAgent({ text: "boom" }, scripted([new Error("upstream 500")])));
  const abort = new Error("aborted");
  abort.name = "AbortError";
  await assert.rejects(runTriageAgent({ text: "stop" }, scripted([abort])));
  // feedback on an automatic decision
  rgai.decisionOutcome("runTriageAgent", true);

  // ── spans
  const spans = spanExporter.getFinishedSpans();
  const spanNames = new Set(spans.map((s) => s.name));
  assert.ok(spanNames.has("invoke_agent runTriageAgent"));
  assert.ok(spanNames.has("chat claude-sonnet-4-5"));
  assert.ok(spanNames.has("execute_tool lookup_order"));
  const chatSpan = spans.find((s) => s.name === "chat claude-sonnet-4-5");
  assert.equal(chatSpan.attributes["gen_ai.operation.name"], "chat");
  assert.equal(chatSpan.attributes["gen_ai.system"], "anthropic");
  assert.equal(chatSpan.attributes["gen_ai.request.model"], "claude-sonnet-4-5");
  assert.equal(chatSpan.attributes["gen_ai.usage.input_tokens"], 100);
  assert.equal(chatSpan.attributes["gen_ai.usage.output_tokens"], 20);
  const agentSpanIds = new Set(spans.filter((s) => s.name.startsWith("invoke_agent")).map((s) => s.spanContext().spanId));
  const chatParent = chatSpan.parentSpanContext ? chatSpan.parentSpanContext.spanId : chatSpan.parentSpanId;
  assert.ok(agentSpanIds.has(chatParent), "chat span is a child of invoke_agent");
  const failedChat = spans.find((s) => s.name.startsWith("chat") && s.attributes["error.type"]);
  assert.ok(failedChat, "failed LLM call records error.type");

  // ── metrics
  const collected = await reader.collect();
  const byName = {};
  for (const scope of collected.resourceMetrics.scopeMetrics) {
    for (const metric of scope.metrics) byName[metric.descriptor.name] = metric;
  }
  for (const name of [
    "gen_ai.client.operation.duration",
    "gen_ai.client.token.usage",
    "agent.runs",
    "agent.run.duration",
    "agent.run.tokens",
    "agent.cost.usd",
    "agent.tool.calls",
    "agent.decisions",
    "agent.decision.confidence",
  ]) {
    assert.ok(byName[name], `metric ${name} was not emitted`);
  }
  assert.equal(byName["gen_ai.client.operation.duration"].descriptor.unit, "s");
  assert.equal(byName["agent.run.duration"].descriptor.unit, "s");

  const runsByEndReason = {};
  for (const point of byName["agent.runs"].dataPoints) {
    assert.equal(point.attributes["agent.workflow"], "runTriageAgent");
    const key = `${point.attributes.status}/${point.attributes["agent.run.end_reason"]}`;
    runsByEndReason[key] = point.value;
  }
  assert.deepEqual(runsByEndReason, {
    "ok/completed": 2,
    "ok/max_iterations": 1,
    "ok/max_tokens": 1,
    "error/error": 1,
    "error/cancelled": 1,
  });

  const toolStatuses = {};
  for (const point of byName["agent.tool.calls"].dataPoints) {
    assert.equal(point.attributes["gen_ai.tool.name"], "lookup_order");
    toolStatuses[point.attributes.status] = point.value;
  }
  assert.deepEqual(toolStatuses, { ok: 5, invalid_input: 1, error: 1 });

  const outcomes = {};
  for (const point of byName["agent.decisions"].dataPoints) {
    outcomes[point.attributes["agent.decision.outcome"]] = point.value;
    assert.ok(point.attributes["agent.decision.model.version"]);
  }
  assert.deepEqual(outcomes, { human_review: 1, auto_right: 1 });

  const costPoint = byName["agent.cost.usd"].dataPoints[0];
  assert.equal(costPoint.attributes["agent.workflow"], "runTriageAgent");
  assert.equal(costPoint.attributes["gen_ai.request.model"], "claude-sonnet-4-5");
  assert.ok(costPoint.value > 0);

  const tokenTypes = new Set(byName["gen_ai.client.token.usage"].dataPoints.map((p) => p.attributes["gen_ai.token.type"]));
  assert.deepEqual(tokenTypes, new Set(["input", "output"]));

  // ── rgotel runtime: route attributes and job error recording
  const rgotel = requireFromApp("./rgotel.js");
  const tracer = api.trace.getTracer("test");
  await tracer.startActiveSpan("GET", async (serverSpan) => {
    const handler = rgotel.route("GET /orders/:id", async () => "ok");
    assert.equal(await handler({ user: { id: "u-1" }, headers: { "x-tenant-id": "t-9" } }, {}), "ok");
    serverSpan.end();
  });
  const failingJob = rgotel.job("cron nightly", () => {
    throw new Error("job failed");
  });
  assert.throws(() => failingJob());
  const finished = spanExporter.getFinishedSpans();
  const server = finished.find((s) => s.name === "GET");
  assert.equal(server.attributes["http.route"], "/orders/:id");
  assert.equal(server.attributes["enduser.id"], "u-1");
  assert.equal(server.attributes["tenant.id"], "t-9");
  const jobSpan = finished.find((s) => s.name === "cron nightly");
  assert.equal(jobSpan.status.code, api.SpanStatusCode.ERROR);

  await tracerProvider.shutdown();
});
