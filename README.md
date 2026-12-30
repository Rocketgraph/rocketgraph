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
  <img src="https://img.shields.io/badge/license-Apache_2.0-blue" alt="Apache 2.0">
  <img src="https://img.shields.io/badge/1M_log_lines-453_Claude_calls-e5484d" alt="1M log lines, 453 Claude calls">
  <img src="https://img.shields.io/badge/cost-%240.10_per_1M_lines-2ea44f" alt="$0.10 per 1M lines">
  <img src="https://img.shields.io/badge/OpenTelemetry-native-blue?logo=opentelemetry" alt="OpenTelemetry">
  <img src="https://img.shields.io/badge/MCP-server-black" alt="MCP server">
</p>

---

<p align="center">
  <img src="./images/readme/anomaly-card.png" alt="A Rocketgraph anomaly: a brand-new error template in orders, who it affects, what to do and the likely cause" width="900">
  <br>
  <sub>A real anomaly from our test shop: a log pattern nobody had seen before, who it hits, what to do, and the likely cause.</sub>
</p>

## Why this exists

Most incidents don't announce themselves on a dashboard. Someone flips a feature flag, a config value changes, or traffic finally reaches a code path nobody has touched in a year. The first sign is usually a log line the system has never written before, on a random Tuesday, with no deploy anywhere near it.

Your monitoring tool shows you what you searched for. Rocketgraph shows you what is **new**:

- it reads **every** log line from the tools you already run, not a sample
- it learns each service's normal log patterns, so there are **no rules or thresholds to write**
- it raises an anomaly when something **new and bad** shows up, with what happened, who it reaches, what to do and the likely cause
- it posts the same alert in **Slack**, and you can ask it questions right there

It started as "diff the logs before and after a deploy". Then SRE teams told us most of their scary incidents had nothing to do with deploys. So it became an always-on check, and the hard part became making "always on" cheap.

## How it works

<p align="center">
  <img src="./images/readme/how-it-works.gif" alt="Log lines become patterns, patterns are compared with memory, only new ones go to Claude" width="900">
</p>

1. **Every line becomes a pattern.** IDs, numbers, hosts and timestamps are stripped, so `charge ch_91x2 approved in 412ms` and `charge ch_4k8q approved in 398ms` are the same thing.
2. **Each pattern is compared with everything seen before**, locally, in about half a millisecond, using character 3-gram similarity in Postgres. Almost every line matches, and costs nothing.
3. **Only patterns that look new go to Claude**, in one call per batch, not one per line. Claude decides whether each one is really new and whether it matters.
4. **New and bad becomes an anomaly**, with the blast radius worked out from your metrics, a remediation plan and the likely cause, in the app and in Slack.

That is what makes reading every line affordable: on a million lines, 453 calls instead of a million.

## The numbers

We ran a public supercomputer log (**BGL**, from [Loghub](https://github.com/logpai/loghub)) through it: learn on the first 50k lines, then read the next 950k **in time order** in batches of 5,000. No shuffling, thresholds fixed before the test, labels used only for scoring.

<p align="center">
  <img src="./images/readme/benchmark.svg" alt="Benchmark: new log patterns stand apart from what was seen before" width="760">
</p>

| Matcher | Claude calls | Cost | False alarms | Missed | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| **Character 3-grams (default)** | **453** | **$0.10** | 7 | 22 | precision 0.93, recall 0.81, 0.5 ms per check |
| TF-IDF | 520 | $0.11 | 41 | 1 | misses least on BGL, but noisy |
| Encoder (bge-small) | 535 | $0.13 | 15 | | F1 0.907, needs more compute |
| Fuzzy matching | 148 | $0.03 | 12 | | blind to new lines that contain old ones |
| Claude on every line | 1,000,000 | ~$233 | | | estimated, not run |

- 147 of 190 batches made **zero** Claude calls.
- Both new alert types after the learning window were caught (alert recall 1.0).
- **Where it still misses:** recall is 0.81, so 22 of 118 new patterns slipped through on BGL. BGL is old and fairly clean; noisy production logs are the next test (see the [roadmap](#roadmap)).

Full method, scoring and why the default isn't fuzzy: **[the benchmark post](https://rocketgraph.sh/blog/detective-benchmarks)**.

## A quick tour

### Alerts in Slack, one message that updates itself

<p align="center">
  <img src="./images/readme/slack-alert.gif" alt="A Rocketgraph alert in Slack with now-vs-usual, log patterns and the most likely cause" width="900">
</p>

Now versus usual, the new log patterns, the most likely cause, and buttons to acknowledge, mute, mark as noise or open it in Rocketgraph.

### Ask for logs without leaving Slack

<p align="center">
  <img src="./images/readme/slack-ask.gif" alt="Asking Rocketgraph for error logs from a Slack thread" width="900">
</p>

Mention `@Rocketgraph` in the thread and ask. It pulls the actual log lines and counts from your backend.

<sub>The two Slack clips are from our product demo.</sub>

### Connect what you already run, read-only

<p align="center">
  <img src="./images/readme/connect-grafana.gif" alt="Connecting Grafana with a read-only service account token" width="900">
</p>

Grafana (Prometheus and Loki through one Viewer token), Datadog, New Relic, SigNoz, ClickHouse, AWS CloudWatch, Google Cloud, Postgres and more. Keys are tested before they are saved, and stored encrypted against your organisation. Nothing is installed in your stack.

<p align="center">
  <img src="./images/readme/connectors.png" alt="The Connectors page" width="900">
</p>

## Agents are first-class users

Rocketgraph is built to be set up and used by coding agents, not just people.

**Set it up from Claude Code, Codex or Cursor.** Paste this into your agent:

```text
Set up Rocketgraph for me by following https://rocketgraph.sh/agent-setup.md
```

The agent opens Rocketgraph in your browser, you sign in with Google and approve a code, and the agent connects what it finds on your machine (Grafana, AWS, Postgres), read-only, asking before it creates anything. It can also make itself a lasting MCP key so it can keep working with Rocketgraph afterwards.

**Use it over MCP.** The hosted server at `https://rocketgraph.sh/mcp` (OAuth, or an `rg_mcp_` token from Settings) gives any MCP client these tools:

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

[`@rgraph/otel-node`](./packages/otel-node) is an open-source agent that reads your Node.js service and adds OpenTelemetry where it matters: routes, outbound calls, database transactions, queues, background jobs and error handlers. With `--ai` it also instruments LLM calls and agent loops.

```bash
export ANTHROPIC_API_KEY=...          # agent mode runs Claude on your own key
npx @rgraph/otel-node init --force    # or --legacy for the deterministic, no-LLM version
```

Send it to a Grafana stack (Grafana Cloud's free tier works), then connect that Grafana to Rocketgraph. The full path is in [Starting from zero](./packages/otel-node#starting-from-zero).

## Get started

**Hosted (fastest).** Sign up at **[rocketgraph.sh](https://rocketgraph.sh)** with Google, connect one source, and anomalies start showing up within the hour while it learns what normal looks like. New accounts get free credits.

**Self-host the open-source engine.** The [`ml/`](./ml) engine clusters logs into templates and flags anomalies, pulling straight from the source you already run:

```bash
git clone https://github.com/Rocketgraph/rocketgraph
cd rocketgraph/ml
cp .env.example .env             # fill in whichever sources you have
docker compose up --build        # http://localhost:9020
curl 'http://localhost:9020/clusters?source=loki&window=1h'
```

No credentials at all? Drop a log file in: `kubectl logs > app.log`, a Datadog export, anything. See the [log-file quickstart](./example-setups/logfile-quickstart/).

## What's in this repo

| Path | What it is |
| --- | --- |
| [`ml/`](./ml) | Open-source log engine: Drain3 templates, Isolation Forest scoring and Half-Space-Trees for streaming anomalies. Connectors for log files, Loki, Datadog, New Relic, CloudWatch, Sentry and ClickHouse. |
| [`packages/otel-node`](./packages/otel-node) | The OpenTelemetry agent for Node.js described above. |
| [`example-setups/`](./example-setups) | Runnable examples: the log-file quickstart, an anomaly-detection quickstart and an instrumented Express bookstore. |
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

### Shipped

- **Always-on log anomaly detection**: character 3-gram "have I seen this" check in Postgres, Claude only for what looks new, one call per batch.
- **Anomalies page** with blast radius, remediation, likely cause, and every Claude call shown in full.
- **Per-account control**: turn detection on or off and set the check interval.
- **Slack app**: self-updating incident messages, acknowledge and mute, and `@Rocketgraph` questions in threads.
- **Agent onboarding**: `agent-setup.md`, device-code sign-in, hosted MCP server with OAuth, and agent-made MCP keys.
- **Connectors** for Grafana, Datadog, New Relic, SigNoz, ClickHouse, CloudWatch, Google Cloud, Postgres, GitHub and ticketing.
- **Public benchmark**: 1M BGL lines, 453 Claude calls, with the misses published.
- **`@rgraph/otel-node`**: Grafana detection, instrumentation at the important places, and GenAI telemetry with `--ai`.

### Now

- Publish the five-window BGL split test next to the 1M run.
- Product Hunt launch and the first design partners on real production logs.

### Next

- **Real, noisy data.** Run on busy Kubernetes systems and on design partners' logs. That is the test that matters, not BGL.
- **Know about changes.** Pull in deploys, feature-flag flips and config changes as events, so an anomaly can say "this started 2 minutes after flag X flipped".
- **Per-service memory.** Learn history per service, so a chatty service doesn't drown out a quiet one.
- **Close the recall gap.** A cheap second check on borderline "seen" lines, without bringing back TF-IDF's false alarms.
- **Memory and runbooks.** Remember past incidents and what fixed them, and attach that to the next alert.
- **More of `otel-node`**: Python and Go, and more framework examples.
- **More sources**: Splunk, Elastic and OpenSearch, Azure Monitor.

### Targets

| Metric | Today (BGL) | Target |
| --- | --- | --- |
| Recall on new patterns | 0.81 | 0.90 or better |
| False alarms per 1M lines | 7 | 10 or fewer |
| Alert recall | 1.0 | 1.0 |
| Cost per 1M lines | $0.10 | under $1, noisy systems included |
| Local check latency | 0.5 ms | under 1 ms |
| Datasets with published results | 1, plus a 16-system test | 3 or more, one of them real production logs |

## Contributing

PRs are welcome. The most useful right now:

- new log sources for the [`ml/`](./ml) engine (Splunk, OpenSearch, Azure Monitor)
- framework support and examples for [`otel-node`](./packages/otel-node) (Fastify, NestJS, Remix, Bun)
- benchmark runs on other Loghub datasets, or on your own logs if you can share the results

## Community

- [Discord](https://discord.gg/dqwkEpSc): questions and design discussions
- [GitHub Issues](https://github.com/Rocketgraph/rocketgraph/issues): bugs and feature requests
- [Blog](https://rocketgraph.sh/blog): how it works, and the numbers behind it

## License

Apache 2.0. See [LICENSE](LICENSE.txt).

---

<p align="center">
  <strong>Alerts you when your logs start acting weird.</strong><br>
  <a href="https://rocketgraph.sh">rocketgraph.sh</a>
</p>
