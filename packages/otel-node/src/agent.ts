/**
 * agent.ts — Claude-powered instrumentation agent.
 *
 * Instead of generating code from string templates, this agent:
 * 1. Reads the user's actual project files (package.json, tsconfig, entry points)
 * 2. Sends the context to Claude with tools to read/write files
 * 3. Claude decides what to create/modify based on the real code
 * 4. Handles edge cases (existing instrumentation, version conflicts, framework quirks)
 */

import Anthropic from "@anthropic-ai/sdk";
import * as fs from "node:fs";
import * as path from "node:path";
import { execSync } from "node:child_process";
import type { GrafanaExporter } from "./grafana.js";
import type { AiSdk } from "./ai.js";

const ROCKETGRAPH_ENDPOINT = "https://ingress.us-east-2.rocketgraph.app";
const ROCKETGRAPH_AI_URL = "https://ai-sre.rocketgraph.app";
const AGENT_MODEL = "claude-sonnet-4-20250514";

// ── Tools the agent can use ────────────────────────────────────────────────

function buildTools(allowSubdirs: boolean): Anthropic.Tool[] {
  const writeScope = allowSubdirs
    ? "Any path inside the project (e.g. 'src/routes/orders.ts'). The original is backed up to <file>.bak once."
    : "Must be a root-level file (e.g. 'instrumentation.ts', not 'src/something.ts')";
  return [
  {
    name: "read_file",
    description:
      "Read the contents of a file in the project directory. Use this to understand the user's code before making changes.",
    input_schema: {
      type: "object" as const,
      properties: {
        path: {
          type: "string",
          description: "Relative path from project root (e.g. 'package.json', 'src/index.ts')",
        },
      },
      required: ["path"],
    },
  },
  {
    name: "write_file",
    description:
      "Write or overwrite a file in the project. " + writeScope,
    input_schema: {
      type: "object" as const,
      properties: {
        path: {
          type: "string",
          description: "Relative path from project root. " + writeScope,
        },
        content: {
          type: "string",
          description: "Full file content to write",
        },
      },
      required: ["path", "content"],
    },
  },
  {
    name: "list_files",
    description:
      "List files in a directory (non-recursive, skips node_modules). Use to understand project structure.",
    input_schema: {
      type: "object" as const,
      properties: {
        path: {
          type: "string",
          description: "Relative directory path from project root (e.g. '.', 'src')",
        },
      },
      required: ["path"],
    },
  },
  {
    name: "run_command",
    description:
      "Run a shell command in the project directory. Use for installing npm packages only.",
    input_schema: {
      type: "object" as const,
      properties: {
        command: {
          type: "string",
          description: "Shell command to run (e.g. 'npm install @opentelemetry/sdk-node')",
        },
      },
      required: ["command"],
    },
  },
];
}

// ── Tool executor ──────────────────────────────────────────────────────────

export interface ExecState {
  allowSubdirs: boolean;
  /** Original content of every file the agent wrote (null = file was created). */
  originals: Map<string, string | null>;
}

/** Real env files can hold secrets: the agent may neither read nor overwrite them. */
function isSecretEnvFile(relPath: string): boolean {
  const base = path.basename(relPath);
  if (base === ".env") return true;
  if (!base.startsWith(".env.")) return false;
  return !/\.(example|sample|template|dist)$/.test(base);
}

/** Resolve a relative path and make sure it stays inside the project. */
function resolveInside(projectDir: string, relPath: string): string | null {
  const root = path.resolve(projectDir);
  const full = path.resolve(root, relPath);
  if (full !== root && !full.startsWith(root + path.sep)) return null;
  return full;
}

function execTool(
  projectDir: string,
  name: string,
  input: Record<string, string>,
  log: (msg: string) => void,
  state: ExecState,
): string {
  if (name === "read_file") {
    if (isSecretEnvFile(input.path)) {
      return `Refused: ${input.path} may contain secrets. Use .env.example for placeholder names.`;
    }
    const filePath = resolveInside(projectDir, input.path);
    if (!filePath) return `Error: path is outside the project: ${input.path}`;
    if (!fs.existsSync(filePath)) return `Error: File not found: ${input.path}`;
    try {
      const content = fs.readFileSync(filePath, "utf-8");
      // Cap at 20k chars to stay within context
      if (content.length > 20000) {
        return content.slice(0, 20000) + "\n... (truncated)";
      }
      return content;
    } catch (e: unknown) {
      return `Error reading file: ${(e as Error).message}`;
    }
  }

  if (name === "write_file") {
    if (isSecretEnvFile(input.path)) {
      return `Refused: ${input.path} may contain secrets. Append placeholder names to .env.example instead.`;
    }
    const filePath = resolveInside(projectDir, input.path);
    if (!filePath) return `Error: path is outside the project: ${input.path}`;
    const relDir = path.dirname(input.path);
    if (!state.allowSubdirs && relDir !== "." && relDir !== "") {
      return `Error: Can only write files in the project root directory. Got: ${input.path}`;
    }
    try {
      const rel = path.relative(projectDir, filePath);
      const exists = fs.existsSync(filePath);
      if (!state.originals.has(rel)) {
        state.originals.set(rel, exists ? fs.readFileSync(filePath, "utf-8") : null);
      }
      // Back up once, so a second write never replaces the pristine original.
      if (exists && !fs.existsSync(filePath + ".bak")) {
        fs.copyFileSync(filePath, filePath + ".bak");
        log(`  Backed up ${rel} → ${rel}.bak`);
      }
      fs.mkdirSync(path.dirname(filePath), { recursive: true });
      fs.writeFileSync(filePath, input.content, "utf-8");
      log(`  Wrote ${rel} (${input.content.length} bytes)`);
      return `Successfully wrote ${rel}`;
    } catch (e: unknown) {
      return `Error writing file: ${(e as Error).message}`;
    }
  }

  if (name === "list_files") {
    const dirPath = resolveInside(projectDir, input.path || ".");
    if (!dirPath) return `Error: path is outside the project: ${input.path}`;
    if (!fs.existsSync(dirPath)) return `Error: Directory not found: ${input.path}`;
    try {
      const entries = fs.readdirSync(dirPath, { withFileTypes: true });
      return entries
        .filter((e) => e.name !== "node_modules" && e.name !== ".git" && e.name !== "dist" && e.name !== ".next")
        .map((e) => (e.isDirectory() ? `${e.name}/` : e.name))
        .join("\n");
    } catch (e: unknown) {
      return `Error listing directory: ${(e as Error).message}`;
    }
  }

  if (name === "run_command") {
    const cmd = input.command;
    // Only allow install commands
    const allowed = /^(npm install|yarn add|pnpm add|bun add)\s/;
    if (!allowed.test(cmd)) {
      return `Error: Only package install commands are allowed. Got: ${cmd}`;
    }
    if (/[;&|`$<>]/.test(cmd)) {
      return `Error: shell operators are not allowed in install commands. Got: ${cmd}`;
    }
    try {
      log(`  Running: ${cmd}`);
      execSync(cmd, { cwd: projectDir, stdio: "pipe", timeout: 120000 });
      return `Command succeeded: ${cmd}`;
    } catch (e: unknown) {
      return `Command failed: ${(e as Error).message}`;
    }
  }

  return `Unknown tool: ${name}`;
}

/** Line numbers (1-based) in `after` whose content is new compared with `before`. */
function changedLines(before: string | null, after: string): number[] {
  const afterLines = after.split("\n");
  const result: number[] = [];
  if (before === null) {
    for (let i = 0; i < afterLines.length; i++) result.push(i + 1);
    return result;
  }
  const remaining = new Map<string, number>();
  for (const line of before.split("\n")) {
    remaining.set(line, (remaining.get(line) || 0) + 1);
  }
  for (let i = 0; i < afterLines.length; i++) {
    const count = remaining.get(afterLines[i]) || 0;
    if (count > 0) {
      remaining.set(afterLines[i], count - 1);
    } else {
      result.push(i + 1);
    }
  }
  return result;
}

/** Collapse [3,4,5,9] into "3-5, 9". */
function formatLineRanges(lines: number[]): string {
  const parts: string[] = [];
  let i = 0;
  while (i < lines.length) {
    let j = i;
    while (j + 1 < lines.length && lines[j + 1] === lines[j] + 1) j++;
    if (i === j) parts.push(String(lines[i]));
    else parts.push(`${lines[i]}-${lines[j]}`);
    i = j + 1;
  }
  return parts.join(", ");
}

export function summarizeTouchedFiles(projectDir: string, state: ExecState): string {
  if (state.originals.size === 0) return "  No files were changed.";
  const lines: string[] = ["  Files touched:"];
  for (const [rel, original] of state.originals) {
    const full = path.join(projectDir, rel);
    if (!fs.existsSync(full)) continue;
    const current = fs.readFileSync(full, "utf-8");
    const touched = changedLines(original, current);
    const label = original === null ? "created" : `backup ${rel}.bak`;
    let where = "no line changes";
    if (touched.length > 0) where = `lines ${formatLineRanges(touched)}`;
    lines.push(`    ${rel}  (${label})  ${where}`);
  }
  return lines.join("\n");
}

// ── System prompt ──────────────────────────────────────────────────────────

const REFERENCE_NEXTJS = `// REFERENCE: Known-good Next.js instrumentation — adapt this, do NOT invent your own patterns.
export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { NodeSDK } = await import("@opentelemetry/sdk-node");
    const { resourceFromAttributes } = await import("@opentelemetry/resources");
    const { ATTR_SERVICE_NAME } = await import("@opentelemetry/semantic-conventions");
    const { OTLPTraceExporter } = await import("@opentelemetry/exporter-trace-otlp-http");
    const { OTLPMetricExporter } = await import("@opentelemetry/exporter-metrics-otlp-http");
    const { OTLPLogExporter } = await import("@opentelemetry/exporter-logs-otlp-http");
    const { PeriodicExportingMetricReader } = await import("@opentelemetry/sdk-metrics");
    const { BatchLogRecordProcessor, LoggerProvider } = await import("@opentelemetry/sdk-logs");

    const ENDPOINT = process.env.OTEL_EXPORTER_OTLP_ENDPOINT || "${ROCKETGRAPH_ENDPOINT}";
    const HEADERS: Record<string, string> = process.env.ROCKETGRAPH_API_KEY
      ? { Authorization: \\\`Bearer \\\${process.env.ROCKETGRAPH_API_KEY}\\\` }
      : {};

    const logExporter = new OTLPLogExporter({ url: \\\`\\\${ENDPOINT}/v1/logs\\\`, headers: HEADERS });
    const loggerProvider = new LoggerProvider({ processors: [new BatchLogRecordProcessor(logExporter)] });

    const sdk = new NodeSDK({
      resource: resourceFromAttributes({ [ATTR_SERVICE_NAME]: process.env.OTEL_SERVICE_NAME || "my-service" }),
      traceExporter: new OTLPTraceExporter({ url: \\\`\\\${ENDPOINT}/v1/traces\\\`, headers: HEADERS }),
      metricReader: new PeriodicExportingMetricReader({
        exporter: new OTLPMetricExporter({ url: \\\`\\\${ENDPOINT}/v1/metrics\\\`, headers: HEADERS }),
        exportIntervalMillis: 60000,
      }),
      logRecordProcessor: new BatchLogRecordProcessor(logExporter),
      instrumentations: [/* detected instrumentations here */],
    });

    sdk.start();

    // Bridge console → OTel logs
    const otelLogger = loggerProvider.getLogger("console");
    const SEV: Record<string, number> = { debug: 5, info: 9, warn: 13, error: 17 };
    for (const [m, l] of [["log","info"],["info","info"],["warn","warn"],["error","error"],["debug","debug"]] as const) {
      const orig = console[m].bind(console);
      console[m] = (...args: unknown[]) => {
        orig(...args);
        try {
          const body = args.map(a => typeof a === "string" ? a : JSON.stringify(a)).join(" ");
          otelLogger.emit({ body, severityNumber: SEV[l] || 9, severityText: l.toUpperCase() });
        } catch {}
      };
    }

    process.on("SIGTERM", () => { sdk.shutdown().catch(() => {}); });
  }
}`;

function endpointSection(grafana: GrafanaExporter | null | undefined): string {
  if (!grafana) {
    return `- OTLP endpoint: ${ROCKETGRAPH_ENDPOINT}
- Auth: Bearer token via ROCKETGRAPH_API_KEY env var`;
  }
  const lines: string[] = [];
  lines.push(`This project sends telemetry to a Grafana stack (${grafana.kind}). Export OTLP over HTTP (http/protobuf) there, NOT to Rocketgraph.`);
  lines.push(`- OTLP endpoint default: ${grafana.endpoint} (always overridable by OTEL_EXPORTER_OTLP_ENDPOINT)`);
  if (grafana.authScheme === "basic") {
    lines.push(`- Auth: HTTP Basic, header Authorization = "Basic " + base64(\`\${process.env.${grafana.authEnvVars[0]}}:\${process.env.${grafana.authEnvVars[1]}}\`). Build it at runtime from these two env vars; never hard-code values.`);
  } else {
    lines.push("- Auth: none (self-hosted). Use `const HEADERS: Record<string, string> = {};`");
  }
  for (const note of grafana.notes) lines.push(`- Note: ${note}`);
  return lines.join("\n");
}

function envNamesFor(grafana: GrafanaExporter | null | undefined): string {
  if (!grafana) return "  ROCKETGRAPH_API_KEY=your_key_here\n  OTEL_SERVICE_NAME={name from package.json}";
  const lines = [`  OTEL_EXPORTER_OTLP_ENDPOINT=${grafana.endpoint}`, "  OTEL_SERVICE_NAME={name from package.json}"];
  for (const name of grafana.authEnvVars) lines.push(`  ${name}=`);
  return lines.join("\n");
}

function aiInitSection(opts: AgentOptions): string {
  if (!opts.ai) return "";
  const sdks = opts.aiSdks || [];
  const lines: string[] = ["", "## AI / LLM instrumentation (--ai)", ""];
  if (sdks.length === 0) {
    lines.push("No LLM SDKs were detected; add nothing AI-specific.");
    return lines.join("\n");
  }
  lines.push("Register these GenAI auto-instrumentations (they follow the OpenTelemetry GenAI semantic conventions) in the instrumentations array, and install them:");
  for (const sdk of sdks) {
    if (sdk.autoInstrumentation) {
      lines.push(`- ${sdk.pkg}: new ${sdk.autoInstrumentation.otelInstrumentation}() from ${sdk.autoInstrumentation.otelPackage}`);
    } else {
      lines.push(`- ${sdk.pkg}: no auto-instrumentation package; it is covered by call-site wrappers from \`otel-node instrument --ai\`.`);
    }
  }
  return lines.join("\n");
}

function buildSystemPrompt(opts: AgentOptions): string {
  return `You are an expert Node.js instrumentation agent. Your job is to add OpenTelemetry instrumentation to a Node.js project so it sends traces, metrics, and logs to ${opts.grafana ? "its Grafana stack" : "Rocketgraph"}.

## What you must do

1. Read package.json to understand the project (framework, dependencies, language)
2. List root files to see the project structure
3. Read any existing instrumentation file and .env.example if present (real .env files are off-limits: they hold secrets)
4. Write an instrumentation file in the project ROOT
5. Append the env var NAMES listed below to .env.example with empty or placeholder values. Do NOT overwrite existing vars — append only if missing.
6. Install the required OpenTelemetry packages

## What you must NOT do

- Do NOT add error handlers, middleware, or any application code
- Do NOT modify source files in src/, lib/, or any subdirectory
- Do NOT refactor or change any existing application code
- ONLY create/update: instrumentation file, .env.example, and package installs

## CRITICAL — use ONLY these imports and patterns

These are the ONLY correct imports for the current OpenTelemetry packages. Do NOT use any other names:

- \`resourceFromAttributes\` from \`@opentelemetry/resources\` — NOT \`Resource\`, NOT \`new Resource()\`
- \`ATTR_SERVICE_NAME\` from \`@opentelemetry/semantic-conventions\` — NOT \`SEMRESATTRS_SERVICE_NAME\`
- \`new LoggerProvider({ processors: [...] })\` — NOT \`loggerProvider.addLogRecordProcessor()\`
- \`const HEADERS: Record<string, string> = ...\` — you MUST include the type annotation. Without it, TypeScript infers a union type that is incompatible with the OTel SDK headers parameter. This is the #1 most common mistake.
- \`BatchLogRecordProcessor\` from \`@opentelemetry/sdk-logs\` for log processing
- Do NOT use \`pino-opentelemetry-transport\` — it spawns a worker thread that crashes on exit

## Reference implementation

Here is a KNOWN-GOOD Next.js instrumentation file. Adapt this pattern — do not invent your own:

${REFERENCE_NEXTJS}

For Express/Fastify/plain Node, use the same SDK setup but without the register() wrapper and NEXT_RUNTIME guard. Use static imports instead of dynamic imports.

## .env handling

- Read .env.example if it exists (never .env or .env.local)
- Append these names if not already present, with placeholder values only:
${envNamesFor(opts.grafana)}
- Do NOT overwrite existing values
- Do NOT remove any existing env vars

## Rules

- ONLY write files in the project root directory. Never modify files in src/, lib/, or any subdirectory.
- Detect the package manager (npm/yarn/pnpm/bun) from lockfiles and use the right install command.
- Use the service name from package.json as OTEL_SERVICE_NAME default.

## Endpoint configuration

${endpointSection(opts.grafana)}
${aiInitSection(opts)}

## After writing files

Tell the user:
1. What files you created/modified
2. What packages you installed
3. What env vars were added to which file
4. How to load the instrumentation (Next.js: automatic, Express: first import)
`;
}

// ── Post-validation: catch known bad patterns ──────────────────────────────

const BAD_PATTERNS: Array<{ pattern: RegExp; fix: string }> = [
  { pattern: /new Resource\s*\(/, fix: "Use resourceFromAttributes() instead of new Resource()" },
  { pattern: /SEMRESATTRS_SERVICE_NAME/, fix: "Use ATTR_SERVICE_NAME instead of SEMRESATTRS_SERVICE_NAME" },
  { pattern: /\.addLogRecordProcessor\(/, fix: "Use LoggerProvider({ processors: [...] }) constructor instead" },
  { pattern: /pino-opentelemetry-transport/, fix: "Use OTLPLogExporter + LoggerProvider instead of pino-opentelemetry-transport" },
  { pattern: /pino\.transport\(/, fix: "Use OTLPLogExporter + LoggerProvider instead of pino.transport()" },
  { pattern: /const HEADERS\s*=\s*process/, fix: "HEADERS must be typed as Record<string, string>. Use: const HEADERS: Record<string, string> = process..." },
  { pattern: /\?\s*{\s*Authorization:.*}\s*:\s*{}(?!\s*as)/, fix: "The ternary { Authorization: ... } : {} must have an explicit Record<string, string> type annotation to avoid TypeScript union errors" },
];

// ── Agent loop ─────────────────────────────────────────────────────────────

export interface AgentOptions {
  projectDir: string;
  /** Rocketgraph API token (rg_live_*) — proxied through ai.rocketgraph.app */
  rocketgraphToken?: string;
  /** Direct Anthropic API key — used if no rocketgraphToken provided */
  anthropicKey?: string;
  log: (msg: string) => void;
  /** Detected Grafana exporter target; null when the gate was skipped with --force and nothing was found. */
  grafana?: GrafanaExporter | null;
  /** --ai: add GenAI / agent instrumentation. */
  ai?: boolean;
  aiSdks?: AiSdk[];
}

function makeClient(opts: AgentOptions): Anthropic {
  // Prefer Rocketgraph proxy (user doesn't need their own Anthropic key)
  // Fall back to direct Anthropic if they have their own key
  if (opts.rocketgraphToken) {
    return new Anthropic({ apiKey: opts.rocketgraphToken, baseURL: ROCKETGRAPH_AI_URL });
  }
  return new Anthropic({ apiKey: opts.anthropicKey });
}

/** Shared tool-use loop. Returns the agent's final text. */
async function runToolLoop(
  client: Anthropic,
  system: string,
  tools: Anthropic.Tool[],
  messages: Anthropic.MessageParam[],
  maxRounds: number,
  opts: AgentOptions,
  state: ExecState,
): Promise<string> {
  let finalMessage = "";
  for (let round = 0; round < maxRounds; round++) {
    const response = await client.messages.create({
      model: AGENT_MODEL,
      max_tokens: 8192,
      system,
      tools,
      messages,
    });

    if (response.stop_reason === "tool_use") {
      const toolResults: Anthropic.ToolResultBlockParam[] = [];
      for (const block of response.content) {
        if (block.type === "tool_use") {
          opts.log(`  → ${block.name}(${JSON.stringify(block.input).slice(0, 100)})`);
          const result = execTool(opts.projectDir, block.name, block.input as Record<string, string>, opts.log, state);
          toolResults.push({ type: "tool_result", tool_use_id: block.id, content: result });
        }
      }
      messages.push({ role: "assistant", content: response.content });
      messages.push({ role: "user", content: toolResults });
      continue;
    }

    // end_turn, max_tokens or anything else: keep the text and stop.
    for (const block of response.content) {
      if (block.type === "text") finalMessage = block.text;
    }
    messages.push({ role: "assistant", content: response.content });
    break;
  }
  return finalMessage;
}

export async function runAgent(opts: AgentOptions): Promise<string> {
  const { projectDir, log } = opts;
  const client = makeClient(opts);
  const system = buildSystemPrompt(opts);
  const tools = buildTools(false);
  const state: ExecState = { allowSubdirs: false, originals: new Map() };

  let target = "Rocketgraph";
  if (opts.grafana) target = `the project's Grafana stack (${opts.grafana.kind})`;

  const messages: Anthropic.MessageParam[] = [
    {
      role: "user",
      content: `Instrument this Node.js project with OpenTelemetry to send traces, metrics, and logs to ${target}.\n\nProject directory: ${projectDir}\n\nStart by reading package.json and listing the root files to understand the project.`,
    },
  ];

  let finalMessage = await runToolLoop(client, system, tools, messages, 10, opts, state);

  // ── Post-validation: check for known bad patterns in written files ────────
  const instrFiles = ["instrumentation.ts", "instrumentation.js"];
  for (const file of instrFiles) {
    const filePath = path.join(projectDir, file);
    if (!fs.existsSync(filePath)) continue;

    const content = fs.readFileSync(filePath, "utf-8");
    const violations = BAD_PATTERNS.filter(({ pattern }) => pattern.test(content));
    if (violations.length === 0) continue;

    log(`  ⚠ Post-validation found ${violations.length} issue(s) in ${file}:`);
    for (const v of violations) {
      log(`    - ${v.fix}`);
    }

    messages.push({
      role: "user",
      content: `VALIDATION FAILED. The instrumentation file you wrote has these issues:\n\n${violations.map((v) => `- ${v.fix}`).join("\n")}\n\nRead the file back, fix these issues, and write the corrected version. Use the reference implementation as your guide.`,
    });
    const fixMessage = await runToolLoop(client, system, tools, messages, 4, opts, state);
    if (fixMessage) finalMessage += "\n\n" + fixMessage;
    log(`  ✓ Validation issues fixed`);
  }

  return finalMessage + "\n\n" + summarizeTouchedFiles(projectDir, state);
}

// ── Instrument agent (code changes: spans at important places, AI) ────────

function buildInstrumentPrompt(opts: AgentOptions): string {
  const aiSection = opts.ai
    ? `
## AI / agent instrumentation (--ai is ON)

LLM SDKs detected: ${(opts.aiSdks || []).map((s) => s.pkg).join(", ") || "none"}.
Use the helpers in rgai (already written next to rgotel). Follow the OpenTelemetry GenAI semantic conventions:
- Every LLM call: \`await rgai.chat({ system: "<gen_ai.system>", model: <model expr> }, () => client.messages.create(...))\`
  (span "chat <model>", gen_ai.client.operation.duration, gen_ai.client.token.usage, tokens + agent.cost.usd)
- Every tool execution: \`await rgai.tool(<tool name>, () => runTheTool(...))\` (span "execute_tool <name>", agent.tool.calls with status ok | error | invalid_input).
  If a tool validates the model's arguments, throw rgai.InvalidToolInputError (or let a ZodError propagate) when they are invalid, so it is counted as invalid_input.
- Every agent entry point: make the function body \`return rgai.agent("<workflow>", async () => { ...original body... });\`
  (span "invoke_agent <name>", agent.runs{agent.workflow,status,agent.run.end_reason}, agent.run.duration, agent.run.tokens)
- Where the agent loop stops because it hit its step cap, call \`rgai.endReason("max_iterations")\` right before leaving. max_tokens is detected automatically from stop_reason / finish_reason.
- Where code decides based on a confidence/probability: \`if (rgai.decision(<condition>, <confidence expr>, <true if condition==true means automatic>))\`.
  Where the code later learns whether an automatic decision was right, call \`rgai.decisionOutcome(<workflow>, <wasCorrect>)\`.
`
    : `
## AI code is OUT OF SCOPE

--ai is off. Do NOT touch LLM SDK calls, agent loops, tool execution or prompts.
`;

  return `You are an expert Node.js observability agent. OpenTelemetry auto-instrumentation is already set up, and a deterministic pass has ALREADY wrapped the common patterns using the helper module rgotel${opts.ai ? " and rgai" : ""} (look for \`rgotel.\`${opts.ai ? " / \`rgai.\`" : ""} in the code). Your job is to cover the important places that pass missed.

## Important places (add spans / attributes / error recording only where missing)

1. HTTP route handlers: \`rgotel.route("<METHOD> <path>", handler)\` sets http.route and enduser.id / tenant.id when req.user / tenant info exists.
2. Outbound calls to third parties: \`rgotel.fetch(...)\` instead of fetch, or \`rgotel.outbound(urlOrHost, () => client.call(...))\` for SDK clients (Stripe, Twilio, S3, ...).
3. DB transactions: \`rgotel.span("db.transaction", { "db.system": "<system>" }, () => ...)\`, or rgotel.txBegin/txEnd around BEGIN/COMMIT/ROLLBACK.
4. Queue producers/consumers: \`rgotel.produce(system, destination, () => send(...))\` and \`rgotel.consumer(system, destination, handler)\`.
5. Background jobs / cron: \`rgotel.job("<name>", fn)\`.
6. Error handlers: \`rgotel.errorHandler(fn)\` (keeps the 4-arg Express shape), \`rgotel.processError(event, fn)\`, \`rgotel.recordError(err)\` inside catch blocks that swallow errors.
${aiSection}
## Rules

- Read a file fully before writing it; write back the COMPLETE file content.
- Keep edits minimal: wrap existing expressions, do not restructure or change business logic.
- Idempotent: if something is already wrapped with rgotel./rgai., leave it alone. Never double-wrap.
- Import the helpers the way the file already imports things (require vs import), relative path to the helper file.
- Do NOT change the instrumentation file, package.json, lockfiles or real .env files.
- At the end, list every file you changed and what you added where.
`;
}

export async function runInstrumentAgent(opts: AgentOptions): Promise<string> {
  const { projectDir } = opts;
  const client = makeClient(opts);
  const state: ExecState = { allowSubdirs: true, originals: new Map() };

  const messages: Anthropic.MessageParam[] = [
    {
      role: "user",
      content: `Add observability at the important places in this Node.js project${opts.ai ? ", including AI / agent instrumentation" : ""}. List the source tree, read the entry points and the files containing routes, outbound calls, DB, queue, job and error-handling code, then add what is missing.\n\nProject directory: ${projectDir}`,
    },
  ];

  const finalMessage = await runToolLoop(client, buildInstrumentPrompt(opts), buildTools(true), messages, 16, opts, state);
  return finalMessage + "\n\n" + summarizeTouchedFiles(projectDir, state);
}
