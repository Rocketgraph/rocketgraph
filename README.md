<p align="center">
  <a href="https://rocketgraph.sh">
    <img alt="Rocketgraph" src="./images/readme/logo.png" width="96">
  </a>
</p>

<h1 align="center">Rocketgraph</h1>

<p align="center">
  <strong>Alerts you when your logs start acting weird.</strong><br>
  Behavioural intelligence for cloud infrastructure: it reads every log line, all the time,<br>
  and tells you the moment your system does something it has never done before.
</p>

<p align="center">
  <a href="https://rocketgraph.sh">Website</a>
  &nbsp;&bull;&nbsp;
  <a href="https://rocketgraph.sh/blog/detective-benchmarks">Benchmark</a>
  &nbsp;&bull;&nbsp;
  <a href="https://rocketgraph.sh/blog">Blog</a>
  &nbsp;&bull;&nbsp;
  <a href="https://rocketgraph.sh/agent-setup.md">Set up with your coding agent</a>
  &nbsp;&bull;&nbsp;
  <a href="#roadmap">Roadmap</a>
  &nbsp;&bull;&nbsp;
  <a href="https://discord.gg/dqwkEpSc">Discord</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/1M_log_lines-453_Claude_calls-e5484d" alt="1M log lines, 453 Claude calls">
  <img src="https://img.shields.io/badge/cost-%240.10_per_1M_lines-2ea44f" alt="$0.10 per 1M lines">
  <img src="https://img.shields.io/badge/OpenTelemetry-native-blue?logo=opentelemetry" alt="OpenTelemetry">
  <img src="https://img.shields.io/badge/MCP-server-black" alt="MCP server">
  <img src="https://img.shields.io/npm/v/@rgraph/otel-node?label=%40rgraph%2Fotel-node" alt="npm">
</p>

---

<p align="center">
  <img src="./images/readme/overview.png" alt="Behavioural intelligence for cloud infrastructure: learns how every service normally behaves and catches the moment one stops" width="900">
</p>

## Why this exists

Most incidents don't announce themselves on a dashboard. Someone flips a feature flag, a config value changes, or traffic finally reaches a code path nobody has touched in a year. The first sign is usually a log line the system has never written before, with no deploy anywhere near it.

Your monitoring tool shows you what you searched for. Rocketgraph shows you what is **new**:

- it reads **every** log line from the tools you already run, not a sample
- it learns each service's normal log patterns, so there are **no rules or thresholds to write**
- it raises an anomaly when something **new and bad** shows up, with what happened, who it reaches, what to do and the likely cause
- it posts the same alert in **Slack**, and you can ask it questions right there

## How it works

<p align="center">
  <img src="./images/readme/log-patterns.png" alt="Every log line becomes a pattern; new patterns and drifting ones stand out from each service's normal rhythm" width="900">
</p>

1. **Every line becomes a pattern.** IDs, numbers, hosts and timestamps are masked, so `charge ch_91x2 approved in 412ms` and `charge ch_4k8q approved in 398ms` are the same pattern.
2. **Each pattern is compared with everything seen before**, locally, using character 3-gram similarity in Postgres (`pg_trgm`), at about 0.5 ms per check. Almost every line matches and costs nothing.
3. **Only patterns that look new go to Claude**, in one call per batch, never one per line. Claude judges whether each is really new and whether it matters.
4. **New and bad becomes an anomaly**, with the blast radius worked out from your metrics, a remediation plan and the likely cause, in the app and in Slack.

That is what makes reading every line affordable: on a million lines, 453 calls instead of a million.

## The numbers

**BGL** (the Blue Gene/L supercomputer log from [Loghub](https://github.com/logpai/loghub)): learn on the first 50k lines, then read the next 950k **in time order**, in 190 batches of 5,000. No shuffling (it leaks future log statements into the learned history), thresholds fixed before the test, labels used only for scoring.

| Matcher | Claude calls | Cost | False alarms | Missed | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| **Character 3-grams (default)** | **453** | **$0.10** | 7 | 22 | precision 0.93, recall 0.81, 0.5 ms per check |
| TF-IDF | 520 | $0.11 | 41 | 1 | misses least on BGL, but noisy |
| Encoder (bge-small) | 535 | $0.13 | 15 | | F1 0.907, needs more compute |
| Fuzzy matching | 148 | $0.03 | 12 | | blind to new lines that contain old ones |
| Claude on every line | 1,000,000 | ~$233 | | | estimated, not run |

- 147 of 190 batches made **zero** Claude calls.
- Both new alert types after the learning window were caught (alert recall 1.0).
- **Where it still misses:** recall is 0.81, so 22 of 118 new patterns slipped through. Across a 16-system Loghub test, fuzzy matching missed 32 new patterns and character 3-grams missed 7, which is why fuzzy isn't the default.

Full method and scoring: **[the benchmark post](https://rocketgraph.sh/blog/detective-benchmarks)**.

## A quick tour

<p align="center">
  <img src="./images/readme/investigation.png" alt="Root cause in 36 seconds: every alert becomes an investigation, from what customers saw to the commit that did it" width="900">
</p>

<p align="center">
  <img src="./images/readme/slack.png" alt="One message, not fifty alerts: related alerts fold into a single Slack thread" width="900">
</p>

<p align="center">
  <img src="./images/readme/memory.png" alt="Knows your system and your team: every investigation adds to its memory" width="900">
</p>

<p align="center">
  <img src="./images/readme/connectors.png" alt="Works with the stack you already run: read-only keys, nothing installed" width="900">
</p>

Grafana (Prometheus and Loki through one Viewer token), Datadog, New Relic, SigNoz, ClickHouse, AWS CloudWatch, Google Cloud, Postgres and more. Keys are tested before they are saved and stored encrypted per organisation. Nothing is installed in your stack.

## Agents are first-class users

**Set it up from Claude Code, Codex or Cursor.** Paste this into your agent:

```text
Set up Rocketgraph for me by following https://rocketgraph.sh/agent-setup.md
```

The agent opens Rocketgraph in your browser, you sign in with Google and approve a code (an OAuth-style device flow), and the agent connects what it finds on your machine (Grafana, AWS, Postgres), read-only, asking before it creates anything. It can then mint a lasting MCP key for itself.

**Use it over MCP.** The hosted server at `https://rocketgraph.sh/mcp` (OAuth 2.1 with dynamic client registration, or an `rg_mcp_` bearer token):

| Tool | What it answers |
| --- | --- |
| `anomalies` | New and unusual log behaviour, with explanation and blast radius |
| `incidents`, `incident_evidence` | What is firing, and the evidence behind it |
| `query_logs`, `query_metrics`, `query_traces` | The raw data, from your own backend |
| `log_patterns`, `new_log_patterns` | What each service normally logs, and what is new |
| `service_health`, `deployments`, `code_changes` | Lining a problem up with what changed |
| `setup_status`, `connect_observability`, `connect_source` | Setup, for agents |

Discovery for agents: [`/llms.txt`](https://rocketgraph.sh/llms.txt) and [`/agent-setup.md`](https://rocketgraph.sh/agent-setup.md).

## No telemetry yet? Start here

[`@rgraph/otel-node`](./packages/otel-node) reads your Node.js service and adds OpenTelemetry where it matters: routes, outbound calls, database transactions, queues, background jobs and error handlers. With `--ai` it also instruments LLM calls and agent loops (OpenTelemetry GenAI conventions).

```bash
export ANTHROPIC_API_KEY=...          # agent mode runs Claude on your own key
npx @rgraph/otel-node init --force    # or --legacy for the deterministic, no-LLM version
```

Send it to a Grafana stack (Grafana Cloud's free tier works), then connect that Grafana to Rocketgraph. Full path: [Starting from zero](./packages/otel-node#starting-from-zero).

## Get started

**Hosted.** Sign up at **[rocketgraph.sh](https://rocketgraph.sh)**, connect one source, and anomalies start showing up within the hour while it learns what normal looks like.

**Self-host the open-source engine.** [`ml/`](./ml) clusters logs into templates and flags anomalies, pulling straight from the source you already run:

```bash
git clone https://github.com/Rocketgraph/rocketgraph
cd rocketgraph/ml
cp .env.example .env             # fill in whichever sources you have
docker compose up --build        # http://localhost:9020
curl 'http://localhost:9020/clusters?source=loki&window=1h'
```

No credentials at all? Drop in a log file (`kubectl logs > app.log`, a Datadog export, anything). See the [log-file quickstart](./example-setups/logfile-quickstart/).

## What's in this repo

| Path | What it is |
| --- | --- |
| [`ml/`](./ml) | Open-source log engine: Drain3 templates, Isolation Forest scoring and Half-Space-Trees for streaming anomalies. Connectors for log files, Loki, Datadog, New Relic, CloudWatch, Sentry and ClickHouse. |
| [`packages/otel-node`](./packages/otel-node) | The OpenTelemetry agent for Node.js. |
| [`example-setups/`](./example-setups) | The log-file quickstart, an anomaly-detection quickstart and an instrumented Express bookstore. |
| [`ml-new-or-seen`](https://github.com/Rocketgraph/rocketgraph/tree/ml-new-or-seen) branch | The "new or seen" checker behind the benchmark (`ml/newcheck`), plus the matcher research and Loghub results (`ml/regex`, `ml/fuzzy`, `ml/patterns`). |

## Integrations

| | |
| --- | --- |
| **Observability sources** | Grafana (Prometheus, Loki), Datadog, New Relic, SigNoz, ClickHouse, AWS CloudWatch, Google Cloud Monitoring, OpenTelemetry |
| **Databases** | Postgres |
| **Alerts in** | Grafana alerts, Prometheus Alertmanager, Datadog |
| **Where you get told** | Slack, the app, MCP clients |
| **Code and changes** | GitHub (commits, deployments, Actions runs) |
| **Ticketing** | Jira, Linear, Plane |

## Roadmap

The detection core works and is cheap. What decides whether it's trustworthy on real production systems is measurement, so the evaluation harness and testing come first.

### Shipped

- **Online novelty detection.** Masking → character 3-gram similarity against per-org pattern memory in Postgres (`pg_trgm`, GIN index) → batched LLM adjudication of new candidates only (one call per batch, per configurable interval). Judge responses cached by pattern hash, so replays cost nothing.
- **Anomaly synthesis.** New-template detection folded with metric deltas (now vs. usual error and line counts per service) into a blast radius, remediation plan and likely-cause chain with stated confidence, plus a full transcript of every model call.
- **Benchmark:** 1M BGL lines in time order, 453 calls, P 0.93 / R 0.81, alert recall 1.0. Plus a 16-system Loghub-2.0 matcher comparison.
- **Agent and MCP surface.** Device-code onboarding, hosted MCP (OAuth 2.1 with dynamic client registration and PKCE S256, or bearer tokens), and agent-minted tokens.
- **`@rgraph/otel-node` 0.5.0.** Grafana-stack detection, deterministic idempotent codemods, and GenAI semantic-convention instrumentation.

### 1. Evaluation harness and testing (highest priority)

Our own harness is the bottleneck: every algorithm change below is only as good as our ability to measure it. The plan:

- **Deterministic replay harness.**
  - Versioned datasets: Loghub-2.0 (BGL, HDFS, Thunderbird, OpenStack, Spark and the rest of the 16 systems) plus our own fault-injected corpora.
  - Strict temporal splits, frozen thresholds and pinned judge-prompt versions, with labels used only for scoring.
  - A single command reproduces any published number from a commit hash.
- **Complete metric set**, reported per dataset and as mean ± stdev:
  - pattern-level precision, recall and F1
  - alert recall
  - time-to-detect, in lines and seconds from a pattern's first occurrence to its anomaly
  - LLM calls and $ per 1M lines
  - share of batches with zero calls
  - local check latency, p50 and p99
- **Statistical robustness.** Finish the five-window BGL study (random 1M windows, 80/20 temporal split; 2 of 5 done), then extend it to every Loghub system. Bootstrap confidence intervals on recall and false-alarm rate.
- **Regression gate in CI.** Every change to masking, the matcher, thresholds or the judge prompt runs the harness. The build fails on a recall drop over 1 point, a false-alarm rise over 10% or a cost rise over 10%.
- **Fault injection on live systems.** A microservice testbed (our synthetic shop) with scripted failure modes, measuring detection and false alarms under realistic churn:
  - feature-flag flips
  - config regressions (timeouts, pool sizes)
  - dormant code-path activation
  - dependency latency and partial outages
  - certificate and credential expiry
  - log-format drift after deploys
- **Judge reliability.** Agreement between Claude-as-judge and human labels, calibration of its "matters" decisions, inter-model agreement (Haiku vs. Sonnet), and a cost/quality curve per model and effort level.
- **Robustness suites.**
  - multi-line stack traces, JSON and logfmt
  - high-cardinality identifiers
  - non-English messages
  - PII-masking correctness
  - very chatty services next to near-silent ones
- **Load and soak tests.**
  - sustained 10k+ lines/s per tenant: ingestion lag, Postgres index growth, and memory per million patterns
  - many-tenant isolation under load
- **Dogfooding.** Rocketgraph monitoring Rocketgraph's own production, with every miss written up.

### 2. Better algorithms

- **Close the recall gap (0.81 → ≥ 0.90).**
  - A cascaded matcher: the character 3-gram gate first, then a second scorer (TF-IDF or a quantized int8 subword encoder on CPU) only within the borderline similarity band, so TF-IDF's false alarms don't come back.
  - Per-service thresholds calibrated from judged history (isotonic regression).
- **Containment-aware similarity.** An asymmetric token-containment score, so `payment failed: retries exhausted` is not absorbed by a remembered `payment failed`. This is the subset blind spot that rules out fuzzy matching today.
- **Learned masking.** Classify each token as variable or constant from per-position entropy and value cardinality (beyond regex and Drain-style masking), cutting false "new" verdicts caused by unseen identifiers.
- **Absence and rate anomalies.**
  - Model inter-arrival times per pattern (EWMA and Poisson baselines) to catch regular patterns that go silent.
  - Seasonal baselines (STL and Holt-Winters) on per-pattern counts, for "seen before, but 38× normal".
- **Per-service memory.**
  - Pattern memory partitioned by service, with a shared pool of known-safe patterns.
  - TTL and decay for retired patterns, and tenant-isolated storage.
- **Change attribution.**
  - Ingest deploys, feature-flag changes (OpenFeature, LaunchDarkly, Unleash) and config changes as events.
  - Score each anomaly's onset against change times and lead/lag across services, so an alert can say "started 2 minutes after flag X flipped".
- **Topology-aware root cause.** Propagate along the OpenTelemetry service graph and trace parentage to separate origin from symptoms, and rank candidates by causal precedence.
- **Budgeted adjudication.**
  - Adaptive batch sizing and a severity-ordered queue, to hold LLM spend under a per-tenant ceiling during incident storms.
  - Hard per-window call caps that degrade gracefully.
- **Incident memory and runbooks.** Store incident→fix pairs with their evidence, retrieve them by pattern and topology similarity, and attach the previous fix to new alerts.

### 3. Research and publications

- **Whitepaper: online log novelty detection at LLM-affordable cost.**
  - Method, harness and full Loghub-2.0 results.
  - Ablations over masking, matcher, threshold and batch size.
  - Comparisons with established log-anomaly baselines where they can be reproduced, and the negative results.
- **Whitepaper: LLM-as-judge for operational novelty.** Agreement, calibration, failure modes, and cost/quality trade-offs.
- **Reproducibility package.** Open-source the harness, the dataset splits, the scoring code and the judge-response cache, so anyone can reproduce every table from a commit hash.
- **Public results page**, updated on every release, with per-dataset numbers and regressions called out.

### 4. Platform

- **Streaming ingestion.**
  - A push path (OTLP logs receiver) alongside the pull connectors.
  - Checkpointed, idempotent batch processing with backpressure.
- **Postgres at scale.** Partitioning pattern memory by tenant and service, `pg_trgm` index tuning, and BYOC parity with the hosted service.
- **MCP.** Anomaly subscriptions (push, not just poll), and approval-gated write tools.
- **`otel-node` → Python and Go.** The same Grafana-aware, deterministic codemod approach, plus framework examples (Fastify, NestJS, Django, FastAPI).
- **More sources.** Splunk, Elastic and OpenSearch, Azure Monitor.

### Targets

| Metric | Today | Target |
| --- | --- | --- |
| Recall on new patterns (BGL) | 0.81 | ≥ 0.90 |
| False alarms per 1M lines | 7 | ≤ 10, including noisy multi-service systems |
| Alert recall | 1.0 | 1.0 |
| Cost per 1M lines | $0.10 | < $1 on noisy systems |
| Local check latency | 0.5 ms | < 1 ms p99 |
| Datasets with published results | 1 + a 16-system test | full Loghub-2.0 + one real production corpus |
| Harness regression gate | none | required on every merge |

## Contributing

PRs are welcome. The most useful right now:

- harness runs on other Loghub datasets, or on your own logs if you can share the results
- new log sources for the [`ml/`](./ml) engine (Splunk, OpenSearch, Azure Monitor)
- framework support and examples for [`otel-node`](./packages/otel-node)

## Community

- [Discord](https://discord.gg/dqwkEpSc): questions and design discussions
- [GitHub Issues](https://github.com/Rocketgraph/rocketgraph/issues): bugs and feature requests
- [Blog](https://rocketgraph.sh/blog): how it works, and the numbers behind it

## License

See [LICENSE](LICENSE.txt).

---

<p align="center">
  <a href="https://www.nvidia.com/en-us/startups/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./images/readme/nvidia-inception-dark.png">
      <img alt="NVIDIA Inception Program" src="./images/readme/nvidia-inception-light.png" width="200">
    </picture>
  </a>
</p>

<p align="center">
  <strong>Alerts you when your logs start acting weird.</strong><br>
  <a href="https://rocketgraph.sh">rocketgraph.sh</a>
</p>
