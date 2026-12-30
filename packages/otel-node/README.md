# `@rgraph/otel-node`

**Instruments a Node.js backend with OpenTelemetry, but only when the repo sends its telemetry to a Grafana stack.** It checks for Grafana first, points the OTLP exporter at the Alloy, collector or Grafana Cloud endpoint it finds, and then adds spans at the places auto-instrumentation can't see. With `--ai` it also instruments LLM calls, tool calls and agent loops, following the OpenTelemetry GenAI conventions.

There are two modes:

- **Agent mode** (default): a Claude-powered agent reads the code and writes the instrumentation.
- **`--legacy`**: deterministic and pattern-based, with no LLM. Every edit is reproducible, and re-running it changes nothing, so it is safe for CI.

## Starting from zero

No telemetry yet, and no Grafana? Use Grafana Cloud's free tier as the backend:

1. Create a free stack at grafana.com. On its **OpenTelemetry** page, copy the OTLP endpoint and the generated auth header.
2. Point the SDK at it. These are the standard OpenTelemetry variables, so put them wherever your app gets its env:

   ```bash
   export OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp-gateway-<region>.grafana.net/otlp
   export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic <from the Grafana page>"
   ```

3. Instrument the service. `--force` skips the Grafana check, since the repo doesn't mention Grafana yet:

   ```bash
   export ANTHROPIC_API_KEY=...   # agent mode runs Claude on your own key
   npx @rgraph/otel-node init --force
   ```

   No Anthropic key? Add `--legacy` for the deterministic, no-LLM version.

4. Connect that Grafana stack to [Rocketgraph](https://rocketgraph.sh/connect). It starts learning your log patterns straight away.

Running everything locally instead? `docker run -p 3000:3000 -p 4318:4318 grafana/otel-lgtm` gives you Grafana, Loki, Tempo and Prometheus in one container, and the default endpoint (`http://localhost:4318`) already points at it.

---

## 1. Grafana detection gate

`init` and `instrument` scan the repo before changing anything. Each signal they find adds to a score, and they only act when the score reaches **3**:

| Signal | Where | Weight |
| --- | --- | --- |
| Container images `grafana/grafana`, `loki`, `tempo`, `mimir`, `alloy`, `agent`, `otel-lgtm`, `pyroscope` | `docker-compose*.yml`, `compose*.yml` | 3 each (`otel-lgtm` 5) |
| The same images, or the `grafana.github.io/helm-charts` repo | Kubernetes manifests, Helm charts and values | 3 |
| Grafana Cloud URLs: `*.grafana.net`, `otlp-gateway-*` | env files, config, source | 5 |
| `GRAFANA_*`, `LOKI_*`, `TEMPO_*`, `MIMIR_*`, `ALLOY_*` env var **names** | `.env.example`, `.env`, yaml/json/toml config | 2 per prefix |
| Grafana provisioning (`provisioning/datasources`, `provisioning/dashboards`, datasource yaml) | anywhere | 3 |
| Alloy / Grafana Agent config (`*.alloy`, `*.river`, `agent.yaml`) | anywhere | 3 |
| `@grafana/faro-*` dependencies | any `package.json` | 3 |
| Prometheus `scrape_configs` | yaml | 1, and only counted when another Grafana signal is present |

If the score is too low, the command prints everything it checked plus any weak signals it found, then exits with code **2**. No files are written. Use `--force` to skip the gate.

From env files the scanner keeps variable **names** only. Values are never printed. It also strips any `user:pass@` part from URLs it reports.

### Exporter configuration

The exporter is always OTLP over HTTP (`http/protobuf`), and `OTEL_EXPORTER_OTLP_ENDPOINT` always overrides the target below. The target is chosen in this order:

1. **Grafana Cloud**: `https://otlp-gateway-<region>.grafana.net/otlp`, using Basic auth built at runtime from `GRAFANA_CLOUD_INSTANCE_ID` and `GRAFANA_CLOUD_API_TOKEN`. If the repo already has its own `GRAFANA_*_INSTANCE_ID` / `*_TOKEN` names, those are used instead.
2. **A compose collector**, in preference order Alloy, `otel-lgtm`, Grafana Agent, OTel Collector, Tempo: `http://<service>:4318`. If the app isn't in the same compose file and the port is published, it uses `http://localhost:4318`.
3. **Alloy or Agent in Kubernetes**: `http://alloy:4318` (adjust the service DNS name).
4. **An `OTEL_EXPORTER_OTLP_ENDPOINT` already in the repo's env or compose files.**

`init --legacy` also adds the endpoint, the service name and the auth variable names to `.env.example` with **empty placeholders**. It never reads or writes a real `.env`.

## 2. Instrumentation at the important places

`otel-node instrument` wraps existing expressions with small helpers from a generated `rgotel.js`/`.ts` module. It adds the import line for you.

| Place | Before | After |
| --- | --- | --- |
| HTTP route handlers | `app.get("/orders/:id", handler)` | `app.get("/orders/:id", rgotel.route("GET /orders/:id", handler))`: sets `http.route`, plus `enduser.id` / `tenant.id` when `req.user` or tenant info is present; records thrown or rejected errors |
| Outbound third-party calls | `fetch(url)`, `axios.get(url)` | `rgotel.fetch(url)`, `rgotel.outbound(url, () => axios.get(url))`: a `call <host>` span with `peer.service`; 4xx/5xx responses are marked as errors; query strings are dropped |
| DB transactions | `client.query("BEGIN")` … `COMMIT` / `ROLLBACK`, `prisma.$transaction`, `knex.transaction` | a `db.transaction` span with `db.system` and the outcome |
| Queue producers | kafkajs `producer.send`, amqplib `sendToQueue`/`publish`, BullMQ `queue.add`, SQS `SendMessageCommand` | a `publish <destination>` PRODUCER span |
| Queue consumers | `eachMessage`, `channel.consume`, BullMQ `new Worker`, sqs-consumer `handleMessage` | a `process <destination>` CONSUMER span per message |
| Background jobs / cron | `setInterval`, `cron.schedule`, `new CronJob`, `schedule.scheduleJob`, `agenda.define` | each run is its own root span, with errors recorded |
| Error handlers | Express `(err, req, res, next)`, Fastify `setErrorHandler`, `process.on("uncaughtException")` | the error is recorded on the active span, and Express's 4-argument shape is kept. If an Express app has no error middleware, `app.use(rgotel.expressErrorHandler)` is added before `listen()`; it records the error and passes it on unchanged |

How the edits behave:

- **Minimal.** Each edit wraps one expression. Nothing is restructured.
- **Idempotent.** Anything already wrapped is skipped, so a second run reports `Nothing to change`.
- **Backed up.** Each changed file gets a `<file>.bak` copy of the original on the first change; later runs never overwrite it.
- **Reported.** Every file and line touched is printed, for example `L15  route  GET /orders/:id`.

In agent mode, `instrument` runs the same deterministic pass first. The agent then covers whatever the patterns missed, such as SDK clients or catch blocks that swallow errors, and prints the files and line ranges it changed.

## 3. `--ai`: GenAI and agent instrumentation

Without `--ai`, LLM code is never touched. With it:

| SDK | Auto-instrumentation (added by `init --ai`) | Call-site wrapper (added by `instrument --ai`) |
| --- | --- | --- |
| `openai` | `@opentelemetry/instrumentation-openai` (GenAI semconv spans and metrics) | `rgai.chat` adds the agent metrics only, so nothing is counted twice |
| `@anthropic-ai/sdk` | none (hand-written) | `rgai.chat`: span, GenAI metrics and agent metrics |
| `@google/generative-ai` | none (hand-written) | `rgai.chat` |
| `ai` (Vercel AI SDK) | its built-in spans, turned on by adding `experimental_telemetry: { isEnabled: true }` | `rgai.chat` for `generateText` / `generateObject` |
| `langchain`, `@langchain/*` | `@traceloop/instrumentation-langchain` | none |
| `llamaindex` | `@traceloop/instrumentation-llamaindex` | none |

What it finds and wraps:

- **LLM calls**: `client.messages.create(...)` becomes `rgai.chat({ system: "anthropic", model: MODEL }, () => client.messages.create(...))`.
- **Tool calls**: `runTool(name, input)`, `executeTool`, `callTool`, `handleToolCall` and similar become `rgai.tool(name, () => runTool(name, input))`.
- **Agent loops**: async functions named `*agent*`, or ones that call an LLM inside a loop, get their body wrapped in `return rgai.agent("<function name>", async () => { ... })`.
- **Step caps**: after a `for (let i = 0; i < MAX; i++)` loop that calls an LLM and has no `break`, it adds `rgai.endReason("max_iterations")`.
- **Confidence-gated decisions**: `if (x.confidence >= T)` becomes `if (rgai.decision(x.confidence >= T, x.confidence, true))`. Also matches `probability`, `prob` and `score`.

### Spans (OpenTelemetry GenAI semantic conventions)

| Span | Attributes |
| --- | --- |
| `chat <model>` (CLIENT) | `gen_ai.operation.name=chat`, `gen_ai.system` (also `gen_ai.provider.name`), `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons`, `error.type` |
| `execute_tool <name>` | `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `error.type` |
| `invoke_agent <name>` | `gen_ai.operation.name=invoke_agent`, `gen_ai.agent.name`, `agent.run.end_reason`, `agent.run.tokens` |

### Metrics (the names the Rocketgraph product reads)

| Metric | Type, unit | Attributes |
| --- | --- | --- |
| `gen_ai.client.operation.duration` | histogram, `s` | `gen_ai.operation.name`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.response.model`, `error.type` |
| `gen_ai.client.token.usage` | histogram, `{token}` | same as above, plus `gen_ai.token.type` = `input` \| `output` |
| `agent.runs` | counter | `agent.workflow`, `status` = `ok` \| `error`, `agent.run.end_reason` = `completed` \| `error` \| `max_tokens` \| `max_iterations` \| `cancelled` |
| `agent.run.duration` | histogram, `s` | `agent.workflow`, `status` |
| `agent.run.tokens` | histogram, `{token}` | `agent.workflow` |
| `agent.cost.usd` | counter, `USD` | `agent.workflow`, `gen_ai.request.model` |
| `agent.tool.calls` | counter | `agent.workflow`, `gen_ai.tool.name`, `status` = `ok` \| `error` \| `invalid_input` |
| `agent.decisions` | counter | `agent.workflow`, `agent.decision.outcome` = `auto_right` \| `auto_wrong` \| `human_review`, `agent.decision.model.version` |
| `agent.decision.confidence` | histogram, `1` | `agent.workflow`, `agent.decision.model.version` |

How some of these values are set:

- **`agent.run.end_reason`**
  - `max_tokens`: the last model response stopped at its output limit (Anthropic `stop_reason: "max_tokens"`, OpenAI `finish_reason: "length"`, Responses API `max_output_tokens`, Gemini `MAX_TOKENS`).
  - `max_iterations`: the loop hit its step cap, detected by the `rgai.endReason("max_iterations")` line that `instrument --ai` adds after the loop. You can also call it yourself.
  - `cancelled`: the run threw an `AbortError` or `APIUserAbortError`.
  - `error`: any other exception.
  - `completed`: everything else.
- **`agent.tool.calls` `status`**
  - `invalid_input`: the tool rejected the model's arguments before doing any work. This covers a `ZodError`, a `ValidationError`, an ajv error, any error whose message says "invalid input/argument" or "validation failed", and throwing `rgai.InvalidToolInputError`.
  - `error`: the tool failed while doing its own work.
- **`agent.decisions`**
  - `human_review` is recorded when the decision is routed to a human.
  - An automatic decision is counted once the truth is known: call `rgai.decisionOutcome(workflow, wasCorrect)` to record `auto_right` or `auto_wrong`.
  - `agent.decision.model.version` is `AGENT_MODEL_VERSION` if set, otherwise the last model used in the run.
- **`agent.cost.usd`** is computed from `rgai-prices.js`/`.ts`. That table is created once, never overwritten, and ships with **PLACEHOLDER prices**. Replace them with your real per-million-token prices.

## Commands

| Command | What it does |
| --- | --- |
| `otel-node detect` | JSON: framework, libraries, LLM SDKs, and `grafana` (verdict, score, evidence, what was checked, exporter). No changes. |
| `otel-node init [--legacy] [--ai] [--force]` | Gate, then write the instrumentation file (exporting to the detected Grafana endpoint) and install packages. |
| `otel-node instrument [--legacy] [--ai] [--force] [--dry-run]` | Gate, then add spans, attributes and error recording at the important places (plus GenAI/agent telemetry with `--ai`). |
| `otel-node uninstall` | Remove the generated instrumentation file and its `.bak`. Code edits are not reverted; restore the `*.bak` files to undo them. |

| Flag | Purpose |
| --- | --- |
| `--dir <path>` | Project directory (default: cwd). |
| `--force` | Skip the Grafana gate. |
| `--ai` | GenAI and agent instrumentation (see above). |
| `--legacy` | Deterministic mode, no LLM. |
| `--endpoint <url>` | Override the detected OTLP endpoint (legacy `init`). |
| `--service-name <name>` | Override the service name (legacy `init`). Defaults to `package.json` `name`. |
| `--exporter otlp-http \| otlp-grpc \| console` | Exporter type (legacy `init`). |
| `--skip-install`, `--dry-run` | Don't install packages / don't write files. |

Agent mode runs Claude on your own account: set `ANTHROPIC_API_KEY`. `--legacy` needs no key at all. The agent is never allowed to read or write real `.env` files.

## Examples

```bash
# What would it do? (read-only)
npx @rgraph/otel-node detect | jq .grafana

# Deterministic, CI-safe: instrumentation file + spans at the important places
npx @rgraph/otel-node init --legacy
npx @rgraph/otel-node instrument --legacy

# Same, plus LLM / agent telemetry
npx @rgraph/otel-node init --legacy --ai
npx @rgraph/otel-node instrument --legacy --ai

# Not a Grafana repo, but instrument anyway
npx @rgraph/otel-node instrument --legacy --force
```

On a repo without Grafana:

```text
  Not a Grafana stack: /path/to/repo
  Score 0 (needs 3). Nothing was written.

  Checked:
    - docker-compose / compose files for grafana, loki, tempo, mimir, alloy, grafana-agent, otel-lgtm, pyroscope images
    - ...
  Run with --force to instrument anyway.
```

## Development

```bash
npm install
npm test        # builds, then runs node:test against test/fixtures (no LLM API calls)
```

`test/fixtures/grafana-app` is an Express app with an Alloy, Loki, Tempo, Mimir and Grafana compose stack, an outbound `fetch`, a `pg` transaction, and an Anthropic tool-calling agent loop. `test/fixtures/plain-app` has Datadog and Prometheus but no Grafana.

The tests cover:

- the gate passing and failing correctly
- the files written
- idempotency on a second run
- `--ai` adding the GenAI and agent instrumentation, and AI code being left alone without it
- a runtime check: the instrumented agent runs against a scripted fake client, and the emitted spans and metrics are checked with in-memory OTel exporters

## License

Apache 2.0 (matches the parent Rocketgraph project). See [LICENSE.txt](../../LICENSE.txt).
