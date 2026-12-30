/**
 * ai.ts — `--ai`: find LLM SDK usage and add GenAI + agent instrumentation.
 *
 * Auto-instrumentation packages are preferred where they exist and follow the
 * GenAI semantic conventions; hand-written wrappers (rgai.*) cover the rest
 * and add the agent.* metrics no package emits.
 *
 *   SDK                    auto-instrumentation (instrumentation file)     call-site wrapper
 *   openai                 @opentelemetry/instrumentation-openai          rgai.chat (agent metrics only)
 *   @anthropic-ai/sdk      — (hand-written)                               rgai.chat (span + metrics)
 *   @google/generative-ai  — (hand-written)                               rgai.chat (span + metrics)
 *   ai (Vercel AI SDK)     built-in experimental_telemetry (spans)        rgai.chat (metrics)
 *   langchain/@langchain/* @traceloop/instrumentation-langchain           —
 *   llamaindex             @traceloop/instrumentation-llamaindex          —
 *
 * Agent-level code (agent loops, tool calls, confidence-gated decisions) is
 * found by simple, conservative patterns and wrapped with rgai.agent,
 * rgai.tool and rgai.decision.
 */

import * as fs from "node:fs";
import * as path from "node:path";
import type { DetectedLibrary, ProjectInfo } from "./detector.js";
import type { FileReport } from "./codemods.js";
import {
  eachMatch,
  callArgs,
  wrapRange,
  insertText,
  alreadyWrappedCall,
  stringLiteralValue,
  quote,
  type EditContext,
} from "./codemods.js";
import { findClose, findObjectProperty } from "./scan.js";
import { rgaiHelperSource, rgaiPricesSource, type ModuleStyle } from "./helpers.js";

export interface AiSdk {
  name: string;
  pkg: string;
  system: string;
  autoInstrumentation: DetectedLibrary | null;
}

const AI_SDKS: Array<{ name: string; match: (dep: string) => boolean; system: string; auto: DetectedLibrary | null }> = [
  {
    name: "OpenAI",
    match: (d) => d === "openai",
    system: "openai",
    auto: {
      name: "OpenAI (GenAI semconv)",
      pkg: "openai",
      otelInstrumentation: "OpenAIInstrumentation",
      otelPackage: "@opentelemetry/instrumentation-openai",
    },
  },
  { name: "Anthropic", match: (d) => d === "@anthropic-ai/sdk", system: "anthropic", auto: null },
  {
    name: "Google Generative AI",
    match: (d) => d === "@google/generative-ai" || d === "@google/genai",
    system: "gcp.gemini",
    auto: null,
  },
  { name: "Vercel AI SDK", match: (d) => d === "ai", system: "vercel.ai", auto: null },
  {
    name: "LangChain",
    match: (d) => d === "langchain" || d.startsWith("@langchain/"),
    system: "langchain",
    auto: {
      name: "LangChain",
      pkg: "langchain",
      otelInstrumentation: "LangChainInstrumentation",
      otelPackage: "@traceloop/instrumentation-langchain",
    },
  },
  {
    name: "LlamaIndex",
    match: (d) => d === "llamaindex",
    system: "llamaindex",
    auto: {
      name: "LlamaIndex",
      pkg: "llamaindex",
      otelInstrumentation: "LlamaIndexInstrumentation",
      otelPackage: "@traceloop/instrumentation-llamaindex",
    },
  },
];

/** Which LLM SDKs does package.json declare? */
export function detectAiSdks(dependencies: string[]): AiSdk[] {
  const found: AiSdk[] = [];
  for (const sdk of AI_SDKS) {
    let matchedPkg: string | null = null;
    for (const dep of dependencies) {
      if (sdk.match(dep)) {
        matchedPkg = dep;
        break;
      }
    }
    if (matchedPkg) {
      found.push({ name: sdk.name, pkg: matchedPkg, system: sdk.system, autoInstrumentation: sdk.auto });
    }
  }
  return found;
}

/** Auto-instrumentation libraries to add to the instrumentation file with --ai. */
export function aiAutoInstrumentations(info: ProjectInfo): DetectedLibrary[] {
  const libs: DetectedLibrary[] = [];
  for (const sdk of info.aiSdks) {
    if (sdk.autoInstrumentation) libs.push(sdk.autoInstrumentation);
  }
  return libs;
}

// ── Call-site patterns ──────────────────────────────────────────────────────

const LLM_CALL_PATTERNS: RegExp[] = [
  /\.messages\.create\(/,
  /\.chat\.completions\.create\(/,
  /\.responses\.create\(/,
  /\.generateContent\(/,
  /(?<![\w$.])(generateText|generateObject|streamText|streamObject)\(/,
  /\brgai\.chat\(/,
];

function hasLlmCall(text: string): boolean {
  for (const pattern of LLM_CALL_PATTERNS) {
    if (pattern.test(text)) return true;
  }
  return false;
}

function hasSdk(info: ProjectInfo, system: string): boolean {
  return info.aiSdks.some((s) => s.system === system);
}

/** Only files that actually use an LLM SDK are touched by the AI rules. */
export function fileHasAiUsage(text: string, info: ProjectInfo): boolean {
  if (info.aiSdks.length === 0) return false;
  return hasLlmCall(text);
}

/** `model:` from the request object if it is a literal or a simple identifier. */
function modelExpression(ctx: EditContext, openParen: number): string | null {
  const call = callArgs(ctx.text, openParen);
  if (!call || call.args.length === 0) return null;
  const first = call.args[0];
  if (ctx.text[first.start] !== "{") return null;
  const value = findObjectProperty(ctx.text, first.start, "model");
  if (!value) return null;
  const valueText = ctx.text.slice(value.start, value.end);
  if (stringLiteralValue(valueText) !== null) return valueText;
  if (/^[\w$]+(\.[\w$]+)*$/.test(valueText)) return valueText;
  return null;
}

function wrapLlmCall(
  ctx: EditContext,
  pattern: RegExp,
  system: string,
  label: string,
  modelFor: (match: RegExpExecArray, open: number) => string | null
): void {
  eachMatch(ctx, pattern, (m) => {
    if (alreadyWrappedCall(ctx.text, m.index)) return null;
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call) return null;
    const model = modelFor(m, open);
    let options = `{ system: ${quote(system)} }`;
    if (model) options = `{ system: ${quote(system)}, model: ${model} }`;
    const prefix = `rgai.chat(${options}, () => `;
    wrapRange(ctx, m.index, call.close + 1, prefix, ")", "ai-chat", `${label}${model ? " model=" + model : ""}`);
    ctx.usesAi = true;
    return open + prefix.length + 1;
  });
}

function ruleLlmCalls(ctx: EditContext, info: ProjectInfo): void {
  if (hasSdk(info, "anthropic")) {
    wrapLlmCall(ctx, /([A-Za-z_$][\w$.]*)\.messages\.create\(/g, "anthropic", "anthropic messages.create", (_m, open) =>
      modelExpression(ctx, open)
    );
  }
  if (hasSdk(info, "openai")) {
    wrapLlmCall(ctx, /([A-Za-z_$][\w$.]*)\.chat\.completions\.create\(/g, "openai", "openai chat.completions.create", (_m, open) =>
      modelExpression(ctx, open)
    );
    wrapLlmCall(ctx, /([A-Za-z_$][\w$.]*)\.responses\.create\(/g, "openai", "openai responses.create", (_m, open) =>
      modelExpression(ctx, open)
    );
  }
  if (hasSdk(info, "gcp.gemini")) {
    wrapLlmCall(ctx, /([A-Za-z_$][\w$.]*)\.generateContent\(/g, "gcp.gemini", "gemini generateContent", (m) => {
      // GenerativeModel exposes the model name as `.model`.
      return `${m[1]}.model`;
    });
  }
  if (hasSdk(info, "vercel.ai")) {
    ruleVercelAi(ctx);
  }
}

function ruleVercelAi(ctx: EditContext): void {
  const importsAi = /from\s+["']ai["']|require\(\s*["']ai["']\s*\)/.test(ctx.text);
  if (!importsAi) return;

  // 1. Turn on the SDK's built-in OpenTelemetry spans.
  const callPattern = /(?<![\w$.])(generateText|generateObject|streamText|streamObject)\(\s*\{/g;
  eachMatch(ctx, callPattern, (m) => {
    const brace = m.index + m[0].length - 1;
    const close = findClose(ctx.text, brace);
    if (close === -1) return null;
    const objectText = ctx.text.slice(brace, close + 1);
    if (objectText.includes("experimental_telemetry")) return null;
    insertText(ctx, brace + 1, " experimental_telemetry: { isEnabled: true },");
    ctx.marks.push({ index: brace, kind: "ai-telemetry", detail: `${m[1]} experimental_telemetry` });
    ctx.usesAi = true;
    return brace + 1;
  });

  // 2. Metrics + agent accounting for the non-streaming calls.
  wrapLlmCall(ctx, /(?<![\w$.])(generateText|generateObject)\(/g, "vercel.ai", "ai generateText/generateObject", () => null);
}

const TOOL_CALL = /(?<![\w$])((?:[A-Za-z_$][\w$]*\.)*(?:run|execute|call|invoke|handle|dispatch)Tool(?:Call|Use)?)\(/g;

function ruleToolCalls(ctx: EditContext): void {
  eachMatch(ctx, TOOL_CALL, (m) => {
    const before = ctx.text.slice(Math.max(0, m.index - 20), m.index);
    if (/(function|async)\s+$/.test(before)) return null; // a definition
    if (alreadyWrappedCall(ctx.text, m.index)) return null;
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call) return null;
    const after = ctx.text.slice(call.close + 1, call.close + 40);
    if (/^\s*(:[^{=]*)?(\{|=>)/.test(after)) return null; // method definition or arrow params
    const functionName = m[1].split(".").pop() || m[1];
    let toolName = quote(functionName);
    if (call.args.length > 0) {
      const firstText = ctx.text.slice(call.args[0].start, call.args[0].end);
      if (/^[\w$]+(\.[\w$]+)*$/.test(firstText) || stringLiteralValue(firstText) !== null) toolName = firstText;
    }
    const prefix = `rgai.tool(${toolName}, () => `;
    wrapRange(ctx, m.index, call.close + 1, prefix, ")", "ai-tool", `${m[1]} name=${toolName}`);
    ctx.usesAi = true;
    return open + prefix.length + 1;
  });
}

/** Wrap the body of agent functions in rgai.agent(...). */
function ruleAgents(ctx: EditContext): void {
  const patterns: RegExp[] = [
    /\basync\s+function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(/g,
    /(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*async\s+function\s*\(/g,
    /(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*async\s*\(/g,
    /^[ \t]*(?:(?:public|private|protected|static)\s+)*async\s+([A-Za-z_$][\w$]*)\s*\(/gm,
  ];

  for (const pattern of patterns) {
    eachMatch(ctx, pattern, (m) => {
      const name = m[1];
      if (name === "function") return null;
      const open = m.index + m[0].length - 1;
      const paramsClose = findClose(ctx.text, open);
      if (paramsClose === -1) return null;

      // Find the body brace: after `)`, optional `: ReturnType`, optional `=>`.
      const rest = ctx.text.slice(paramsClose + 1, paramsClose + 200);
      const header = rest.match(/^\s*(?::[^{=]*)?(?:=>\s*)?\{/);
      if (!header) return null;
      const bodyOpen = paramsClose + header[0].length;
      const bodyClose = findClose(ctx.text, bodyOpen);
      if (bodyClose === -1) return null;
      const body = ctx.text.slice(bodyOpen + 1, bodyClose);

      if (/^\s*return rgai\.agent\(/.test(body)) return null;
      const namedLikeAgent = /agent/i.test(name);
      const loopsOverLlm = hasLlmCall(body) && /\b(while|for)\s*\(/.test(body);
      if (!namedLikeAgent && !loopsOverLlm) return null;
      if (!hasLlmCall(body) && !/\brgai\.tool\(/.test(body)) return null;

      insertText(ctx, bodyClose, "});\n");
      insertText(ctx, bodyOpen + 1, ` return rgai.agent(${quote(name)}, async () => {`);
      ctx.marks.push({ index: bodyOpen, kind: "ai-agent", detail: `invoke_agent ${name}` });
      ctx.usesAi = true;
      return bodyOpen + 1;
    });
  }
}

/**
 * A `for`/`while` loop that calls an LLM and has a numeric step cap: reaching
 * the statement after the loop means the cap was hit (loops containing
 * `break` are skipped because they can exit early for other reasons).
 */
function ruleMaxIterations(ctx: EditContext): void {
  const loopPattern = /\b(for|while)\s*\(/g;
  eachMatch(ctx, loopPattern, (m) => {
    const open = m.index + m[0].length - 1;
    const headerClose = findClose(ctx.text, open);
    if (headerClose === -1) return null;
    const header = ctx.text.slice(open + 1, headerClose);
    let capped = false;
    if (m[1] === "for" && /^\s*(let|var)\s+[\w$]+\s*=\s*0\s*;\s*[\w$]+\s*<=?\s*[\w$.]+\s*;/.test(header)) capped = true;
    if (m[1] === "while" && /^\s*[\w$]+(\+\+)?\s*<=?\s*[\w$.]+\s*$/.test(header)) capped = true;
    if (!capped) return null;

    const afterHeader = ctx.text.slice(headerClose + 1);
    const braceOffset = afterHeader.search(/\S/);
    if (braceOffset === -1 || afterHeader[braceOffset] !== "{") return null;
    const bodyOpen = headerClose + 1 + braceOffset;
    const bodyClose = findClose(ctx.text, bodyOpen);
    if (bodyClose === -1) return null;
    const body = ctx.text.slice(bodyOpen + 1, bodyClose);
    if (!hasLlmCall(body)) return null;
    if (/\bbreak\b/.test(body)) return null;

    const following = ctx.text.slice(bodyClose + 1, bodyClose + 60);
    if (/^\s*rgai\.endReason\(/.test(following)) return null;
    insertText(ctx, bodyClose + 1, ` rgai.endReason("max_iterations");`);
    ctx.marks.push({ index: bodyClose, kind: "ai-agent", detail: "loop step cap -> end_reason=max_iterations" });
    ctx.usesAi = true;
    return bodyClose + 1;
  });
}

/** if (x.confidence >= THRESHOLD) -> if (rgai.decision(x.confidence >= THRESHOLD, x.confidence, true)) */
function ruleDecisions(ctx: EditContext): void {
  const ifPattern = /\bif\s*\(/g;
  const scoreName = "[\\w$.\\[\\]'\"]*(?:confidence|probability|prob|score)[\\w$.\\[\\]'\"]*";
  const leftForm = new RegExp(`^(${scoreName})\\s*(>=|>|<=|<)\\s*([\\w$.]+)$`, "i");
  const rightForm = new RegExp(`^([\\w$.]+)\\s*(>=|>|<=|<)\\s*(${scoreName})$`, "i");

  eachMatch(ctx, ifPattern, (m) => {
    const open = m.index + m[0].length - 1;
    const close = findClose(ctx.text, open);
    if (close === -1) return null;
    const condition = ctx.text.slice(open + 1, close).trim();
    if (condition.startsWith("rgai.")) return null;

    let confidenceExpr: string | null = null;
    let autoWhenTrue = true;
    const left = condition.match(leftForm);
    const right = condition.match(rightForm);
    if (left) {
      confidenceExpr = left[1];
      autoWhenTrue = left[2].startsWith(">");
    } else if (right) {
      confidenceExpr = right[3];
      autoWhenTrue = right[2].startsWith("<"); // threshold < confidence
    }
    if (!confidenceExpr) return null;

    const condStart = open + 1 + (ctx.text.slice(open + 1, close).length - ctx.text.slice(open + 1, close).trimStart().length);
    const condEnd = condStart + condition.length;
    wrapRange(
      ctx,
      condStart,
      condEnd,
      "rgai.decision(",
      `, ${confidenceExpr}, ${autoWhenTrue})`,
      "ai-decision",
      `${condition} (auto when ${autoWhenTrue})`
    );
    ctx.usesAi = true;
    return condStart + 1;
  });
}

export function applyAiRules(ctx: EditContext, info: ProjectInfo): void {
  ruleLlmCalls(ctx, info);
  ruleToolCalls(ctx);
  ruleMaxIterations(ctx);
  ruleDecisions(ctx);
  ruleAgents(ctx);
}

// ── Helper files ────────────────────────────────────────────────────────────

export interface AiHelperOptions {
  projectDir: string;
  info: ProjectInfo;
  style: ModuleStyle;
  rgaiFile: string;
  pricesFile: string;
  dryRun: boolean;
  writeIfChanged: (file: string, content: string, dryRun: boolean) => "created" | "updated" | "same";
}

/** Which systems already get spans/metrics from auto-instrumentation registered in the instrumentation file. */
function autoCoverage(projectDir: string, info: ProjectInfo): { spans: string[]; metrics: string[] } {
  const spans: string[] = [];
  const metrics: string[] = [];
  const instrumentationFile = path.join(projectDir, info.instrumentationPath);
  let instrumentationText = "";
  if (fs.existsSync(instrumentationFile)) instrumentationText = fs.readFileSync(instrumentationFile, "utf-8");

  if (instrumentationText.includes("@opentelemetry/instrumentation-openai")) {
    spans.push("openai");
    metrics.push("openai");
  }
  // The Vercel AI SDK emits its own spans once experimental_telemetry is on.
  if (hasSdk(info, "vercel.ai")) spans.push("vercel.ai");
  return { spans, metrics };
}

export function writeAiHelpers(opts: AiHelperOptions): FileReport[] {
  const { projectDir, info, style, rgaiFile, pricesFile, dryRun, writeIfChanged } = opts;
  const reports: FileReport[] = [];

  let pricesSpecifier = "./rgai-prices";
  if (style === "esm") pricesSpecifier = "./rgai-prices.js";
  if (style === "ts" && info.tsModuleResolution && /node16|nodenext/i.test(info.tsModuleResolution)) {
    pricesSpecifier = "./rgai-prices.js";
  }

  const coverage = autoCoverage(projectDir, info);
  const source = rgaiHelperSource(style, {
    autoSpans: coverage.spans,
    autoMetrics: coverage.metrics,
    pricesSpecifier,
  });
  const status = writeIfChanged(rgaiFile, source, dryRun);
  if (status !== "same") {
    reports.push({
      file: path.relative(projectDir, rgaiFile),
      edits: [{ line: 1, kind: "helper", detail: status === "created" ? "created GenAI/agent helpers" : "updated GenAI/agent helpers" }],
      backup: status === "updated" ? path.relative(projectDir, rgaiFile + ".bak") : null,
      created: status === "created",
    });
  }

  // The price table belongs to the user after the first write.
  if (!fs.existsSync(pricesFile)) {
    if (!dryRun) {
      fs.mkdirSync(path.dirname(pricesFile), { recursive: true });
      fs.writeFileSync(pricesFile, rgaiPricesSource(style), "utf-8");
    }
    reports.push({
      file: path.relative(projectDir, pricesFile),
      edits: [{ line: 1, kind: "helper", detail: "created price table (PLACEHOLDER prices, edit me)" }],
      backup: null,
      created: true,
    });
  }
  return reports;
}
