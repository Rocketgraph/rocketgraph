/**
 * codemods.ts — deterministic, idempotent source edits that add spans,
 * attributes and error recording at the places auto-instrumentation can't see:
 * route handlers, third-party calls, DB transactions, queue producers and
 * consumers, background jobs and error handlers.
 *
 * Every edit is a small wrap of an existing expression, e.g.
 *   app.get("/x", handler)      ->  app.get("/x", rgotel.route("GET /x", handler))
 *   await fetch(url)            ->  await rgotel.fetch(url)
 *   setInterval(sweep, 1000)    ->  setInterval(rgotel.job("interval sweep", sweep), 1000)
 * Before wrapping, each rule checks whether the expression is already wrapped,
 * so running the tool twice changes nothing the second time.
 *
 * With `ai: true` the AI rules in ai.ts run as well (and only then).
 */

import * as fs from "node:fs";
import * as path from "node:path";
import type { ProjectInfo } from "./detector.js";
import {
  findClose,
  splitTopLevel,
  findObjectProperty,
  findExpressionEnd,
  isInLineComment,
  lineOf,
  type Range,
} from "./scan.js";
import { applyAiRules, writeAiHelpers, fileHasAiUsage } from "./ai.js";
import { rgotelHelperSource, type ModuleStyle } from "./helpers.js";

// ── Edit context ────────────────────────────────────────────────────────────

export interface Mark {
  index: number;
  kind: string;
  detail: string;
}

export interface EditContext {
  text: string;
  marks: Mark[];
  usesOtel: boolean;
  usesAi: boolean;
}

export function insertText(ctx: EditContext, index: number, value: string): void {
  ctx.text = ctx.text.slice(0, index) + value + ctx.text.slice(index);
  for (const mark of ctx.marks) {
    if (mark.index >= index) mark.index += value.length;
  }
}

/** Wrap text[start, end) as `${prefix}<original>${suffix}` and record a mark. */
export function wrapRange(
  ctx: EditContext,
  start: number,
  end: number,
  prefix: string,
  suffix: string,
  kind: string,
  detail: string
): void {
  insertText(ctx, end, suffix);
  insertText(ctx, start, prefix);
  ctx.marks.push({ index: start, kind, detail });
}

/**
 * Run `handle` for every match of `pattern` (must have the g flag). The
 * handler returns the index where scanning should continue, or null to
 * continue right after the match.
 */
export function eachMatch(
  ctx: EditContext,
  pattern: RegExp,
  handle: (match: RegExpExecArray) => number | null
): void {
  let cursor = 0;
  let guard = 0;
  while (guard < 5000) {
    guard++;
    pattern.lastIndex = cursor;
    const match = pattern.exec(ctx.text);
    if (!match) break;
    if (isInLineComment(ctx.text, match.index)) {
      cursor = match.index + match[0].length;
      continue;
    }
    const next = handle(match);
    let newCursor = match.index + match[0].length;
    if (next !== null) newCursor = next;
    if (newCursor <= match.index) newCursor = match.index + 1;
    cursor = newCursor;
  }
}

/** True when the call starting at `start` is already the body of one of our `() =>` wrappers. */
export function alreadyWrappedCall(text: string, start: number): boolean {
  const before = text.slice(Math.max(0, start - 300), start);
  return /(rgotel|rgai)\.\w+\([^;]*\(\) => $/.test(before);
}

/** True when an argument expression is already one of our wrappers. */
export function alreadyWrappedArg(argText: string): boolean {
  return argText.startsWith("rgotel.") || argText.startsWith("rgai.");
}

/** Does this expression look like a function (literal or reference)? */
export function looksLikeFunction(argText: string): boolean {
  if (/^(async\s+)?function\b/.test(argText)) return true;
  if (/^(async\s*)?\([^)]*\)\s*(:\s*[^=]+)?=>/.test(argText)) return true;
  if (/^(async\s+)?[\w$]+\s*=>/.test(argText)) return true;
  if (/^[\w$]+(\.[\w$]+)*$/.test(argText)) return true;
  return false;
}

/** If an argument is a plain string literal (no interpolation), return its value. */
export function stringLiteralValue(argText: string): string | null {
  const match = argText.match(/^(['"`])([^'"`$\\]*)\1$/);
  if (!match) return null;
  return match[2];
}

/** A JS string literal for generated code. */
export function quote(value: string): string {
  return JSON.stringify(value);
}

/** Get call arguments for the call whose `(` is at openIndex. */
export function callArgs(text: string, openIndex: number): { close: number; args: Range[] } | null {
  const close = findClose(text, openIndex);
  if (close === -1) return null;
  return { close, args: splitTopLevel(text, openIndex, close) };
}

// ── Non-AI rules ────────────────────────────────────────────────────────────

const ROUTE_RECEIVER = /^(app|router|server|api|fastify|routes|\w*Router|\w*App|\w*Server)$/;

function ruleRoutes(ctx: EditContext): void {
  const pattern = /\b([A-Za-z_$][\w$]*)\.(get|post|put|patch|delete|all)\(\s*(['"`])([^'"`$]+)\3\s*,/g;
  eachMatch(ctx, pattern, (m) => {
    if (!ROUTE_RECEIVER.test(m[1])) return null;
    const open = m.index + m[0].indexOf("(");
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length < 2) return null;
    const last = call.args[call.args.length - 1];
    const lastText = ctx.text.slice(last.start, last.end);
    if (alreadyWrappedArg(lastText)) return null;
    if (!looksLikeFunction(lastText)) return null;
    const method = m[2] === "all" ? "ALL" : m[2].toUpperCase();
    const name = `${method} ${m[4]}`;
    wrapRange(ctx, last.start, last.end, `rgotel.route(${quote(name)}, `, ")", "route", name);
    ctx.usesOtel = true;
    return open + 1;
  });
}

const FOUR_PARAMS = /^(async\s+)?(function\s*[\w$]*\s*)?\(\s*[\w$]+(\s*:\s*[^,]+)?\s*,\s*[\w$]+(\s*:\s*[^,]+)?\s*,\s*[\w$]+(\s*:\s*[^,]+)?\s*,\s*[\w$]+(\s*:\s*[^,)]+)?\s*\)/;

function ruleErrorHandlers(ctx: EditContext): void {
  // Express-style 4-argument error middleware.
  const usePattern = /\b([A-Za-z_$][\w$]*)\.use\(/g;
  eachMatch(ctx, usePattern, (m) => {
    if (!ROUTE_RECEIVER.test(m[1])) return null;
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length === 0) return null;
    const last = call.args[call.args.length - 1];
    const lastText = ctx.text.slice(last.start, last.end);
    if (alreadyWrappedArg(lastText)) return null;
    if (!FOUR_PARAMS.test(lastText)) return null;
    wrapRange(ctx, last.start, last.end, "rgotel.errorHandler(", ")", "error-handler", `${m[1]}.use(err, req, res, next)`);
    ctx.usesOtel = true;
    return open + 1;
  });

  // Fastify setErrorHandler.
  const fastifyPattern = /\.setErrorHandler\(/g;
  eachMatch(ctx, fastifyPattern, (m) => {
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length !== 1) return null;
    const arg = call.args[0];
    const argText = ctx.text.slice(arg.start, arg.end);
    if (alreadyWrappedArg(argText) || !looksLikeFunction(argText)) return null;
    wrapRange(ctx, arg.start, arg.end, "rgotel.errorHandler(", ")", "error-handler", "setErrorHandler");
    ctx.usesOtel = true;
    return open + 1;
  });

  // process.on("uncaughtException" | "unhandledRejection", fn)
  const processPattern = /\bprocess\.on\(\s*(['"])(uncaughtException|unhandledRejection)\1\s*,/g;
  eachMatch(ctx, processPattern, (m) => {
    const open = m.index + m[0].indexOf("(");
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length !== 2) return null;
    const arg = call.args[1];
    const argText = ctx.text.slice(arg.start, arg.end);
    if (alreadyWrappedArg(argText) || !looksLikeFunction(argText)) return null;
    wrapRange(ctx, arg.start, arg.end, `rgotel.processError(${quote(m[2])}, `, ")", "error-handler", `process ${m[2]}`);
    ctx.usesOtel = true;
    return open + 1;
  });

  // An Express app with no error middleware at all: add one before listen().
  const isExpressApp = /\bexpress\(\s*\)/.test(ctx.text);
  const hasErrorMiddleware = /rgotel\.(errorHandler|expressErrorHandler)/.test(ctx.text);
  if (isExpressApp && !hasErrorMiddleware) {
    const listen = /^([ \t]*)([A-Za-z_$][\w$]*)\.listen\(/m.exec(ctx.text);
    if (listen && ROUTE_RECEIVER.test(listen[2])) {
      const line = `${listen[1]}${listen[2]}.use(rgotel.expressErrorHandler); // otel-node: record unhandled route errors, then defer to the next handler\n`;
      insertText(ctx, listen.index, line);
      ctx.marks.push({ index: listen.index, kind: "error-handler", detail: "added express error middleware" });
      ctx.usesOtel = true;
    }
  }
}

function ruleOutbound(ctx: EditContext): void {
  // Global fetch -> rgotel.fetch (adds a "call <host>" span with peer.service and error status).
  const fetchPattern = /(?<![\w$.])fetch\(/g;
  eachMatch(ctx, fetchPattern, (m) => {
    const before = ctx.text.slice(Math.max(0, m.index - 20), m.index);
    if (/(function|async|\bdef)\s+$/.test(before)) return null;
    const open = m.index + m[0].length - 1;
    const close = findClose(ctx.text, open);
    if (close === -1) return null;
    const after = ctx.text.slice(close + 1, close + 40);
    if (/^\s*(:[^{]*)?\{/.test(after)) return null; // method definition: fetch(url) { ... }
    insertText(ctx, m.index, "rgotel.");
    ctx.marks.push({ index: m.index, kind: "outbound", detail: "fetch" });
    ctx.usesOtel = true;
    return m.index + "rgotel.".length + m[0].length;
  });

  // axios.get(url, ...) etc.
  const axiosPattern = /(?<![\w$.])axios\.(get|post|put|patch|delete|request)\(/g;
  eachMatch(ctx, axiosPattern, (m) => {
    if (alreadyWrappedCall(ctx.text, m.index)) return null;
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call) return null;
    let target = quote("axios");
    if (call.args.length > 0) {
      const firstText = ctx.text.slice(call.args[0].start, call.args[0].end);
      if (/^[\w$.]+$/.test(firstText) || stringLiteralValue(firstText) !== null) target = firstText;
    }
    wrapRange(ctx, m.index, call.close + 1, `rgotel.outbound(${target}, () => `, ")", "outbound", `axios.${m[1]}`);
    ctx.usesOtel = true;
    return open + 1;
  });
}

function ruleDbTransactions(ctx: EditContext, dbSystem: string): void {
  // client.query("BEGIN") / ("COMMIT") / ("ROLLBACK")
  const txPattern = /([A-Za-z_$][\w$.]*)\.query\(\s*(['"`])(BEGIN|START TRANSACTION|COMMIT|ROLLBACK)\b[^'"`]*\2\s*\)/gi;
  eachMatch(ctx, txPattern, (m) => {
    if (alreadyWrappedCall(ctx.text, m.index)) return null;
    const receiver = m[1];
    const statement = m[3].toUpperCase();
    let prefix = "";
    if (statement === "BEGIN" || statement === "START TRANSACTION") {
      prefix = `rgotel.txBegin(${receiver}, ${quote(dbSystem)}, () => `;
    } else if (statement === "COMMIT") {
      prefix = `rgotel.txEnd(${receiver}, "commit", () => `;
    } else {
      prefix = `rgotel.txEnd(${receiver}, "rollback", () => `;
    }
    const end = m.index + m[0].length;
    wrapRange(ctx, m.index, end, prefix, ")", "db-transaction", `${receiver}.query(${statement})`);
    ctx.usesOtel = true;
    return end + prefix.length + 1;
  });

  // prisma.$transaction(...), knex.transaction(...), sequelize.transaction(...)
  const callbackPattern = /([A-Za-z_$][\w$.]*)\.(\$transaction|transaction)\(/g;
  eachMatch(ctx, callbackPattern, (m) => {
    if (alreadyWrappedCall(ctx.text, m.index)) return null;
    const before = ctx.text.slice(Math.max(0, m.index - 12), m.index);
    if (/(function|async)\s+$/.test(before)) return null;
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call) return null;
    const prefix = `rgotel.span("db.transaction", { "db.system": ${quote(dbSystem)} }, () => `;
    wrapRange(ctx, m.index, call.close + 1, prefix, ")", "db-transaction", `${m[1]}.${m[2]}`);
    ctx.usesOtel = true;
    return open + prefix.length + 1;
  });
}

function destinationFromArgs(ctx: EditContext, args: Range[], index: number, property: string | null): string | null {
  if (args.length <= index) return null;
  const arg = args[index];
  const argText = ctx.text.slice(arg.start, arg.end);
  const literal = stringLiteralValue(argText);
  if (literal !== null) return literal;
  if (property && argText.startsWith("{")) {
    const value = findObjectProperty(ctx.text, arg.start, property);
    if (value) return stringLiteralValue(ctx.text.slice(value.start, value.end));
  }
  return null;
}

function ruleQueues(ctx: EditContext): void {
  // Producers: wrap the call in a PRODUCER span.
  const producers: Array<{ pattern: RegExp; system: string; destArg: number; destProp: string | null }> = [
    { pattern: /([A-Za-z_$][\w$.]*[Pp]roducer)\.(send|sendBatch)\(/g, system: "kafka", destArg: 0, destProp: "topic" },
    { pattern: /([A-Za-z_$][\w$.]*(?:[Cc]hannel|\bch))\.(sendToQueue|publish)\(/g, system: "rabbitmq", destArg: 0, destProp: null },
    { pattern: /([A-Za-z_$][\w$.]*[Qq]ueue)\.(add|addBulk)\(/g, system: "bullmq", destArg: 0, destProp: null },
    { pattern: /([A-Za-z_$][\w$.]*)\.(send)\(\s*new\s+SendMessage(?:Batch)?Command\(/g, system: "aws_sqs", destArg: -1, destProp: null },
  ];

  for (const producer of producers) {
    eachMatch(ctx, producer.pattern, (m) => {
      if (alreadyWrappedCall(ctx.text, m.index)) return null;
      const open = m.index + m[1].length + 1 + m[2].length;
      if (ctx.text[open] !== "(") return null;
      const call = callArgs(ctx.text, open);
      if (!call) return null;
      let destination: string | null = null;
      if (producer.destArg >= 0) {
        destination = destinationFromArgs(ctx, call.args, producer.destArg, producer.destProp);
      }
      const destText = destination === null ? "null" : quote(destination);
      const prefix = `rgotel.produce(${quote(producer.system)}, ${destText}, () => `;
      wrapRange(ctx, m.index, call.close + 1, prefix, ")", "queue-producer", `${producer.system} ${m[1]}.${m[2]}`);
      ctx.usesOtel = true;
      return open + prefix.length + 1;
    });
  }

  // Consumers given as an object property: kafkajs eachMessage/eachBatch, sqs-consumer handleMessage.
  const propertyPattern = /\b(eachMessage|eachBatch|handleMessage|handleMessageBatch)\s*:\s*/g;
  eachMatch(ctx, propertyPattern, (m) => {
    const valueStart = m.index + m[0].length;
    const valueEnd = findExpressionEnd(ctx.text, valueStart);
    if (valueEnd === -1) return null;
    const valueText = ctx.text.slice(valueStart, valueEnd).trim();
    if (alreadyWrappedArg(valueText) || !looksLikeFunction(valueText)) return null;
    const trimmedEnd = valueStart + ctx.text.slice(valueStart, valueEnd).trimEnd().length;
    const system = m[1].startsWith("each") ? "kafka" : "aws_sqs";
    wrapRange(ctx, valueStart, trimmedEnd, `rgotel.consumer(${quote(system)}, null, `, ")", "queue-consumer", `${system} ${m[1]}`);
    ctx.usesOtel = true;
    return valueStart + 1;
  });

  // channel.consume(queue, fn)
  const consumePattern = /([A-Za-z_$][\w$.]*(?:[Cc]hannel|\bch))\.consume\(/g;
  eachMatch(ctx, consumePattern, (m) => {
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length < 2) return null;
    const fn = call.args[1];
    const fnText = ctx.text.slice(fn.start, fn.end);
    if (alreadyWrappedArg(fnText) || !looksLikeFunction(fnText)) return null;
    const destination = destinationFromArgs(ctx, call.args, 0, null);
    const destText = destination === null ? "null" : quote(destination);
    wrapRange(ctx, fn.start, fn.end, `rgotel.consumer("rabbitmq", ${destText}, `, ")", "queue-consumer", `rabbitmq ${m[1]}.consume`);
    ctx.usesOtel = true;
    return open + 1;
  });

  // new Worker(name, processor) — BullMQ. worker_threads Workers take a path and are skipped.
  const workerPattern = /new\s+Worker\(/g;
  eachMatch(ctx, workerPattern, (m) => {
    const open = m.index + m[0].length - 1;
    const call = callArgs(ctx.text, open);
    if (!call || call.args.length < 2) return null;
    const fn = call.args[1];
    const fnText = ctx.text.slice(fn.start, fn.end);
    if (alreadyWrappedArg(fnText) || !looksLikeFunction(fnText)) return null;
    if (stringLiteralValue(fnText) !== null) return null;
    const destination = destinationFromArgs(ctx, call.args, 0, null);
    const destText = destination === null ? "null" : quote(destination);
    wrapRange(ctx, fn.start, fn.end, `rgotel.consumer("bullmq", ${destText}, `, ")", "queue-consumer", "bullmq Worker");
    ctx.usesOtel = true;
    return open + 1;
  });
}

function ruleJobs(ctx: EditContext): void {
  const jobs: Array<{ pattern: RegExp; argIndex: number | "last"; label: (args: string[]) => string }> = [
    { pattern: /\b(?:cron|nodeCron)\.schedule\(/g, argIndex: 1, label: (a) => `cron ${stringLiteralValue(a[0]) ?? "job"}` },
    { pattern: /new\s+CronJob\(/g, argIndex: 1, label: (a) => `cron ${stringLiteralValue(a[0]) ?? "job"}` },
    { pattern: /\bschedule\.scheduleJob\(/g, argIndex: "last", label: (a) => `schedule ${stringLiteralValue(a[0]) ?? "job"}` },
    { pattern: /\b[\w$]*agenda\.define\(/gi, argIndex: "last", label: (a) => `agenda ${stringLiteralValue(a[0]) ?? "job"}` },
    {
      pattern: /(?<![\w$.])setInterval\(/g,
      argIndex: 0,
      label: (a) => {
        if (/^[\w$.]+$/.test(a[0])) return `interval ${a[0]}`;
        return "interval timer";
      },
    },
  ];

  for (const job of jobs) {
    eachMatch(ctx, job.pattern, (m) => {
      const open = m.index + m[0].length - 1;
      const call = callArgs(ctx.text, open);
      if (!call || call.args.length === 0) return null;
      let index = 0;
      if (job.argIndex === "last") index = call.args.length - 1;
      else index = job.argIndex;
      if (index >= call.args.length) return null;
      const target = call.args[index];
      const targetText = ctx.text.slice(target.start, target.end);
      if (alreadyWrappedArg(targetText) || !looksLikeFunction(targetText)) return null;
      const argTexts: string[] = [];
      for (const arg of call.args) argTexts.push(ctx.text.slice(arg.start, arg.end));
      const name = job.label(argTexts);
      wrapRange(ctx, target.start, target.end, `rgotel.job(${quote(name)}, `, ")", "background-job", name);
      ctx.usesOtel = true;
      return open + 1;
    });
  }
}

// ── File discovery and import wiring ────────────────────────────────────────

const SKIP_DIRS = new Set([
  "node_modules",
  ".git",
  "dist",
  "build",
  ".next",
  ".nuxt",
  "coverage",
  "out",
  ".turbo",
  ".tmp",
  "test",
  "tests",
  "__tests__",
  "__mocks__",
]);

const SOURCE_EXTENSIONS = new Set([".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".tsx"]);

export function listSourceFiles(projectDir: string, excluded: Set<string>): string[] {
  const out: string[] = [];
  const queue: string[] = [projectDir];
  while (queue.length > 0) {
    const dir = queue.shift()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (!SKIP_DIRS.has(entry.name) && !entry.name.startsWith(".")) queue.push(full);
        continue;
      }
      if (!entry.isFile()) continue;
      const ext = path.extname(entry.name);
      if (!SOURCE_EXTENSIONS.has(ext)) continue;
      if (entry.name.endsWith(".d.ts")) continue;
      if (/\.(test|spec)\.[cm]?[jt]sx?$/.test(entry.name)) continue;
      if (/\.min\.js$/.test(entry.name)) continue;
      if (/\.config\.[cm]?[jt]s$/.test(entry.name)) continue;
      if (excluded.has(path.resolve(full))) continue;
      out.push(full);
    }
  }
  return out;
}

export function helperStyle(info: ProjectInfo): ModuleStyle {
  if (info.language === "typescript") return "ts";
  if (info.moduleType === "module") return "esm";
  return "cjs";
}

function fileStyle(file: string, text: string, info: ProjectInfo): ModuleStyle {
  const ext = path.extname(file);
  if (ext === ".ts" || ext === ".tsx" || ext === ".mts") return "ts";
  if (ext === ".mjs") return "esm";
  if (ext === ".cjs") return "cjs";
  if (/^\s*(import\s[^(]|export\s)/m.test(text)) return "esm";
  if (info.moduleType === "module") return "esm";
  return "cjs";
}

function importSpecifier(fromFile: string, helperFile: string, style: ModuleStyle, info: ProjectInfo): string {
  let rel = path.relative(path.dirname(fromFile), helperFile).split(path.sep).join("/");
  if (!rel.startsWith(".")) rel = "./" + rel;
  const withoutExt = rel.replace(/\.[cm]?[jt]s$/, "");
  if (style === "cjs") return withoutExt;
  if (style === "esm") return withoutExt + ".js";
  // TypeScript: Node16/NodeNext resolution needs the .js extension; others do not.
  if (info.tsModuleResolution && /node16|nodenext/i.test(info.tsModuleResolution)) return withoutExt + ".js";
  return withoutExt;
}

export function ensureImport(
  ctx: EditContext,
  namespace: string,
  specifier: string,
  style: ModuleStyle
): boolean {
  const existing = new RegExp(`\\b${namespace}\\s*=\\s*require\\(|import\\s+\\*\\s+as\\s+${namespace}\\s+from`);
  if (existing.test(ctx.text)) return false;

  let line = "";
  if (style === "cjs") {
    line = `const ${namespace} = require(${quote(specifier)}); // added by otel-node\n`;
  } else {
    line = `import * as ${namespace} from ${quote(specifier)}; // added by otel-node\n`;
  }

  // Keep a shebang and a "use strict" directive on top.
  let insertAt = 0;
  const shebang = ctx.text.match(/^#![^\n]*\n/);
  if (shebang) insertAt = shebang[0].length;
  const strict = ctx.text.slice(insertAt).match(/^(['"])use strict\1;?[^\n]*\n/);
  if (strict) insertAt += strict[0].length;

  insertText(ctx, insertAt, line);
  ctx.marks.push({ index: insertAt, kind: "import", detail: `${namespace} helpers` });
  return true;
}

// ── Public entry point ──────────────────────────────────────────────────────

export interface FileEdit {
  line: number;
  kind: string;
  detail: string;
}

export interface FileReport {
  file: string; // relative to project
  edits: FileEdit[];
  backup: string | null;
  created: boolean;
}

export interface CodemodOptions {
  projectDir: string;
  info: ProjectInfo;
  ai: boolean;
  dryRun?: boolean;
}

export interface CodemodResult {
  reports: FileReport[];
  helperFiles: string[];
}

function dbSystemFor(info: ProjectInfo): string {
  const names = new Set(info.libraries.map((l) => l.pkg));
  if (names.has("pg")) return "postgresql";
  if (names.has("mysql") || names.has("mysql2")) return "mysql";
  if (names.has("mongodb") || names.has("mongoose")) return "mongodb";
  return "other_sql";
}

function writeIfChanged(file: string, content: string, dryRun: boolean): "created" | "updated" | "same" {
  if (fs.existsSync(file)) {
    const current = fs.readFileSync(file, "utf-8");
    if (current === content) return "same";
    if (!dryRun) {
      if (!fs.existsSync(file + ".bak")) fs.copyFileSync(file, file + ".bak");
      fs.writeFileSync(file, content, "utf-8");
    }
    return "updated";
  }
  if (!dryRun) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content, "utf-8");
  }
  return "created";
}

export function helperDir(projectDir: string, info: ProjectInfo): string {
  if (info.srcDir) return path.join(projectDir, info.srcDir);
  return projectDir;
}

export function helperExt(style: ModuleStyle): string {
  if (style === "ts") return ".ts";
  return ".js";
}

export function runCodemods(opts: CodemodOptions): CodemodResult {
  const { projectDir, info, ai } = opts;
  const dryRun = Boolean(opts.dryRun);
  const style = helperStyle(info);
  const dir = helperDir(projectDir, info);
  const ext = helperExt(style);
  const rgotelFile = path.join(dir, `rgotel${ext}`);
  const rgaiFile = path.join(dir, `rgai${ext}`);
  const pricesFile = path.join(dir, `rgai-prices${ext}`);

  const excluded = new Set<string>([
    path.resolve(rgotelFile),
    path.resolve(rgaiFile),
    path.resolve(pricesFile),
    path.resolve(path.join(projectDir, info.instrumentationPath)),
  ]);

  const reports: FileReport[] = [];
  const helperFiles: string[] = [];
  const dbSystem = dbSystemFor(info);
  let anyOtel = false;
  let anyAi = false;

  for (const file of listSourceFiles(projectDir, excluded)) {
    const original = fs.readFileSync(file, "utf-8");
    const ctx: EditContext = { text: original, marks: [], usesOtel: false, usesAi: false };

    ruleRoutes(ctx);
    ruleErrorHandlers(ctx);
    ruleOutbound(ctx);
    ruleDbTransactions(ctx, dbSystem);
    ruleQueues(ctx);
    ruleJobs(ctx);
    if (ai && fileHasAiUsage(ctx.text, info)) {
      applyAiRules(ctx, info);
    }

    const style = fileStyle(file, ctx.text, info);
    if (ctx.usesOtel || /\brgotel\./.test(ctx.text)) {
      ensureImport(ctx, "rgotel", importSpecifier(file, rgotelFile, style, info), style);
      anyOtel = true;
    }
    if (ctx.usesAi || /\brgai\./.test(ctx.text)) {
      ensureImport(ctx, "rgai", importSpecifier(file, rgaiFile, style, info), style);
      anyAi = true;
    }

    if (ctx.text === original) continue;

    const backup = file + ".bak";
    const hadBackup = fs.existsSync(backup);
    if (!dryRun) {
      if (!hadBackup) fs.copyFileSync(file, backup);
      fs.writeFileSync(file, ctx.text, "utf-8");
    }

    const edits: FileEdit[] = [];
    const sorted = ctx.marks.slice().sort((a, b) => a.index - b.index);
    for (const mark of sorted) {
      edits.push({ line: lineOf(ctx.text, mark.index), kind: mark.kind, detail: mark.detail });
    }
    reports.push({
      file: path.relative(projectDir, file),
      edits,
      backup: path.relative(projectDir, backup),
      created: false,
    });
  }

  // Helper modules. rgotel is needed whenever a file uses it.
  if (anyOtel || fs.existsSync(rgotelFile)) {
    const status = writeIfChanged(rgotelFile, rgotelHelperSource(style), dryRun);
    helperFiles.push(path.relative(projectDir, rgotelFile));
    if (status !== "same") {
      reports.push({
        file: path.relative(projectDir, rgotelFile),
        edits: [{ line: 1, kind: "helper", detail: status === "created" ? "created span helpers" : "updated span helpers" }],
        backup: status === "updated" ? path.relative(projectDir, rgotelFile + ".bak") : null,
        created: status === "created",
      });
    }
  }

  if (ai && (anyAi || fs.existsSync(rgaiFile))) {
    const aiReports = writeAiHelpers({ projectDir, info, style, rgaiFile, pricesFile, dryRun, writeIfChanged });
    for (const r of aiReports) reports.push(r);
    helperFiles.push(path.relative(projectDir, rgaiFile));
    helperFiles.push(path.relative(projectDir, pricesFile));
  }

  return { reports, helperFiles };
}
