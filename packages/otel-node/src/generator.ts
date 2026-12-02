import type { ProjectInfo, DetectedLibrary } from "./detector.js";
import type { GrafanaExporter } from "./grafana.js";

export interface GeneratorOptions {
  endpoint: string;
  serviceName: string;
  exporterType: "otlp-grpc" | "otlp-http" | "console";
  projectInfo: ProjectInfo;
  /** Where a detected Grafana stack receives OTLP. Overrides endpoint and auth. */
  grafana?: GrafanaExporter | null;
  /** Extra instrumentations (e.g. GenAI ones added by --ai). */
  extraLibraries?: DetectedLibrary[];
}

type Style = "ts" | "esm" | "cjs";

function styleFor(projectInfo: ProjectInfo): Style {
  if (projectInfo.language === "typescript") return "ts";
  if (projectInfo.moduleType === "module") return "esm";
  return "cjs";
}

function allLibraries(options: GeneratorOptions): DetectedLibrary[] {
  const libs: DetectedLibrary[] = [];
  const seen = new Set<string>();
  const combined = options.projectInfo.libraries.concat(options.extraLibraries || []);
  for (const lib of combined) {
    const key = `${lib.otelPackage}|${lib.otelInstrumentation}`;
    if (seen.has(key)) continue;
    seen.add(key);
    libs.push(lib);
  }
  return libs;
}

function importStatement(style: Style, names: string, from: string): string {
  if (style === "cjs") return `const { ${names} } = require("${from}");`;
  return `import { ${names} } from "${from}";`;
}

function exporterPackageSuffix(exporterType: string): string {
  if (exporterType === "otlp-grpc") return "grpc";
  return "http";
}

function generateImports(style: Style, libraries: DetectedLibrary[], exporterType: string): string {
  const lines: string[] = [];
  lines.push(importStatement(style, "NodeSDK", "@opentelemetry/sdk-node"));
  lines.push(importStatement(style, "resourceFromAttributes", "@opentelemetry/resources"));
  lines.push(importStatement(style, "ATTR_SERVICE_NAME", "@opentelemetry/semantic-conventions"));

  if (exporterType === "console") {
    lines.push(importStatement(style, "ConsoleSpanExporter", "@opentelemetry/sdk-trace-node"));
  } else {
    const suffix = exporterPackageSuffix(exporterType);
    lines.push(importStatement(style, "OTLPTraceExporter", `@opentelemetry/exporter-trace-otlp-${suffix}`));
    lines.push(importStatement(style, "OTLPMetricExporter", `@opentelemetry/exporter-metrics-otlp-${suffix}`));
    lines.push(importStatement(style, "OTLPLogExporter", `@opentelemetry/exporter-logs-otlp-${suffix}`));
  }

  lines.push(importStatement(style, "PeriodicExportingMetricReader", "@opentelemetry/sdk-metrics"));
  lines.push(importStatement(style, "BatchLogRecordProcessor, LoggerProvider", "@opentelemetry/sdk-logs"));

  for (const lib of libraries) {
    lines.push(importStatement(style, lib.otelInstrumentation, lib.otelPackage));
  }
  return lines.join("\n");
}

/**
 * Endpoint + HEADERS lines. For Grafana Cloud, Basic auth is built from two
 * env vars at runtime; the values are never written to the file.
 */
function endpointAndHeaders(options: GeneratorOptions, ts: boolean, indent: string): string[] {
  const lines: string[] = [];
  const headersType = ts ? ": Record<string, string>" : "";
  const grafana = options.grafana;

  let endpoint = options.endpoint;
  if (grafana) endpoint = grafana.endpoint;

  lines.push(`${indent}const ENDPOINT = process.env.OTEL_EXPORTER_OTLP_ENDPOINT || "${endpoint}";`);

  if (grafana && grafana.authScheme === "basic" && grafana.authEnvVars.length === 2) {
    const idVar = grafana.authEnvVars[0];
    const tokenVar = grafana.authEnvVars[1];
    lines.push(`${indent}// Grafana Cloud OTLP auth: Basic base64(${idVar}:${tokenVar}).`);
    lines.push(`${indent}// Set both env vars in your secret store. Never commit the values.`);
    lines.push(`${indent}const HEADERS${headersType} = {};`);
    lines.push(`${indent}const grafanaInstanceId = process.env.${idVar};`);
    lines.push(`${indent}const grafanaToken = process.env.${tokenVar};`);
    lines.push(`${indent}if (grafanaInstanceId && grafanaToken) {`);
    lines.push(`${indent}  const basic = Buffer.from(\`\${grafanaInstanceId}:\${grafanaToken}\`).toString("base64");`);
    lines.push(`${indent}  HEADERS.Authorization = \`Basic \${basic}\`;`);
    lines.push(`${indent}}`);
  } else if (grafana) {
    lines.push(`${indent}// Self-hosted Grafana stack: no auth header needed.`);
    lines.push(`${indent}const HEADERS${headersType} = {};`);
  } else {
    lines.push(`${indent}const HEADERS${headersType} = process.env.ROCKETGRAPH_API_KEY`);
    lines.push(`${indent}  ? { Authorization: \`Bearer \${process.env.ROCKETGRAPH_API_KEY}\` }`);
    lines.push(`${indent}  : {};`);
  }
  return lines;
}

function consoleBridge(ts: boolean, indent: string): string[] {
  const lines: string[] = [];
  const methodsType = ts ? `: Array<["log" | "info" | "warn" | "error" | "debug", string]>` : "";
  const severityType = ts ? ": Record<string, number>" : "";
  const argsType = ts ? ": unknown[]" : "";
  lines.push(`${indent}// Bridge console.log/warn/error to OpenTelemetry logs`);
  lines.push(`${indent}const otelLogger = loggerProvider.getLogger("console");`);
  lines.push(`${indent}const SEVERITY${severityType} = { debug: 5, info: 9, warn: 13, error: 17 };`);
  lines.push(`${indent}const CONSOLE_METHODS${methodsType} = [["log", "info"], ["info", "info"], ["warn", "warn"], ["error", "error"], ["debug", "debug"]];`);
  lines.push(`${indent}for (const [method, level] of CONSOLE_METHODS) {`);
  lines.push(`${indent}  const original = console[method].bind(console);`);
  lines.push(`${indent}  console[method] = (...args${argsType}) => {`);
  lines.push(`${indent}    original(...args);`);
  lines.push(`${indent}    try {`);
  lines.push(`${indent}      const body = args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ");`);
  lines.push(`${indent}      otelLogger.emit({ body, severityNumber: SEVERITY[level] || 9, severityText: level.toUpperCase() });`);
  lines.push(`${indent}    } catch (err) {`);
  lines.push(`${indent}      // never let telemetry break logging`);
  lines.push(`${indent}    }`);
  lines.push(`${indent}  };`);
  lines.push(`${indent}}`);
  return lines;
}

function generateSdkSetup(options: GeneratorOptions, style: Style, libraries: DetectedLibrary[]): string {
  const { serviceName, exporterType } = options;
  const ts = style === "ts";
  const isOtlp = exporterType !== "console";
  const lines: string[] = [];

  for (const line of endpointAndHeaders(options, ts, "")) lines.push(line);
  lines.push("");

  if (isOtlp) {
    lines.push(`const traceExporter = new OTLPTraceExporter({ url: \`\${ENDPOINT}/v1/traces\`, headers: HEADERS });`);
    lines.push(`const metricExporter = new OTLPMetricExporter({ url: \`\${ENDPOINT}/v1/metrics\`, headers: HEADERS });`);
    lines.push(`const logExporter = new OTLPLogExporter({ url: \`\${ENDPOINT}/v1/logs\`, headers: HEADERS });`);
    lines.push(`const loggerProvider = new LoggerProvider({ processors: [new BatchLogRecordProcessor(logExporter)] });`);
  } else {
    lines.push(`const traceExporter = new ConsoleSpanExporter();`);
  }
  lines.push("");

  lines.push(`const instrumentations = [`);
  for (const lib of libraries) {
    lines.push(`  new ${lib.otelInstrumentation}(),`);
  }
  lines.push(`];`);
  lines.push("");

  lines.push(`const sdk = new NodeSDK({`);
  lines.push(`  resource: resourceFromAttributes({`);
  lines.push(`    [ATTR_SERVICE_NAME]: process.env.OTEL_SERVICE_NAME || "${serviceName}",`);
  lines.push(`  }),`);
  lines.push(`  traceExporter,`);
  if (isOtlp) {
    lines.push(`  metricReader: new PeriodicExportingMetricReader({`);
    lines.push(`    exporter: metricExporter,`);
    lines.push(`    exportIntervalMillis: 60000,`);
    lines.push(`  }),`);
    lines.push(`  logRecordProcessor: new BatchLogRecordProcessor(logExporter),`);
  }
  lines.push(`  instrumentations,`);
  lines.push(`});`);
  lines.push("");
  lines.push(`sdk.start();`);
  lines.push("");

  if (isOtlp) {
    for (const line of consoleBridge(ts, "")) lines.push(line);
    lines.push("");
  }

  lines.push(`process.on("SIGTERM", () => {`);
  lines.push(`  sdk.shutdown().catch(() => {});`);
  lines.push(`});`);
  lines.push("");
  return lines.join("\n");
}

function generateNextjsInstrumentation(options: GeneratorOptions, style: Style, libraries: DetectedLibrary[]): string {
  const { serviceName, exporterType } = options;
  const ts = style === "ts";
  const isOtlp = exporterType !== "console";
  const suffix = exporterPackageSuffix(exporterType);
  const lines: string[] = [];

  lines.push(`export async function register() {`);
  lines.push(`  if (process.env.NEXT_RUNTIME === "nodejs") {`);
  lines.push(`    const { NodeSDK } = await import("@opentelemetry/sdk-node");`);
  lines.push(`    const { resourceFromAttributes } = await import("@opentelemetry/resources");`);
  lines.push(`    const { ATTR_SERVICE_NAME } = await import("@opentelemetry/semantic-conventions");`);
  if (isOtlp) {
    lines.push(`    const { OTLPTraceExporter } = await import("@opentelemetry/exporter-trace-otlp-${suffix}");`);
    lines.push(`    const { OTLPMetricExporter } = await import("@opentelemetry/exporter-metrics-otlp-${suffix}");`);
    lines.push(`    const { OTLPLogExporter } = await import("@opentelemetry/exporter-logs-otlp-${suffix}");`);
  } else {
    lines.push(`    const { ConsoleSpanExporter } = await import("@opentelemetry/sdk-trace-node");`);
  }
  lines.push(`    const { PeriodicExportingMetricReader } = await import("@opentelemetry/sdk-metrics");`);
  lines.push(`    const { BatchLogRecordProcessor, LoggerProvider } = await import("@opentelemetry/sdk-logs");`);
  for (const lib of libraries) {
    lines.push(`    const { ${lib.otelInstrumentation} } = await import("${lib.otelPackage}");`);
  }
  lines.push("");

  for (const line of endpointAndHeaders(options, ts, "    ")) lines.push(line);
  lines.push("");

  if (isOtlp) {
    lines.push(`    const logExporter = new OTLPLogExporter({ url: \`\${ENDPOINT}/v1/logs\`, headers: HEADERS });`);
    lines.push(`    const loggerProvider = new LoggerProvider({ processors: [new BatchLogRecordProcessor(logExporter)] });`);
    lines.push("");
  }

  lines.push(`    const sdk = new NodeSDK({`);
  lines.push(`      resource: resourceFromAttributes({`);
  lines.push(`        [ATTR_SERVICE_NAME]: process.env.OTEL_SERVICE_NAME || "${serviceName}",`);
  lines.push(`      }),`);
  if (isOtlp) {
    lines.push(`      traceExporter: new OTLPTraceExporter({ url: \`\${ENDPOINT}/v1/traces\`, headers: HEADERS }),`);
    lines.push(`      metricReader: new PeriodicExportingMetricReader({`);
    lines.push(`        exporter: new OTLPMetricExporter({ url: \`\${ENDPOINT}/v1/metrics\`, headers: HEADERS }),`);
    lines.push(`        exportIntervalMillis: 60000,`);
    lines.push(`      }),`);
    lines.push(`      logRecordProcessor: new BatchLogRecordProcessor(logExporter),`);
  } else {
    lines.push(`      traceExporter: new ConsoleSpanExporter(),`);
  }
  lines.push(`      instrumentations: [`);
  for (const lib of libraries) {
    lines.push(`        new ${lib.otelInstrumentation}(),`);
  }
  lines.push(`      ],`);
  lines.push(`    });`);
  lines.push("");
  lines.push(`    sdk.start();`);

  if (isOtlp) {
    lines.push("");
    for (const line of consoleBridge(ts, "    ")) lines.push(line);
  }

  lines.push("");
  lines.push(`    process.on("SIGTERM", () => {`);
  lines.push(`      sdk.shutdown().catch(() => {});`);
  lines.push(`    });`);
  lines.push(`  }`);
  lines.push(`}`);
  lines.push("");
  return lines.join("\n");
}

export function generateInstrumentation(options: GeneratorOptions): string {
  const { projectInfo } = options;
  const libraries = allLibraries(options);
  const style = styleFor(projectInfo);
  const isNextjs = projectInfo.framework === "nextjs" || projectInfo.framework === "nuxt";

  // Keep the header free of detection details so re-running produces the same file.
  const header: string[] = ["// Generated by @rgraph/otel-node. Load this before your application code."];
  if (options.grafana) {
    header.push("// Exports OTLP over HTTP to the Grafana stack detected in this repo.");
  }

  if (isNextjs) {
    return header.join("\n") + "\n" + generateNextjsInstrumentation(options, style, libraries);
  }

  const imports = generateImports(style, libraries, options.exporterType);
  const setup = generateSdkSetup(options, style, libraries);
  return `${header.join("\n")}\n${imports}\n\n${setup}`;
}

export function getRequiredPackages(
  projectInfo: ProjectInfo,
  exporterType: string,
  extraLibraries: DetectedLibrary[] = []
): string[] {
  const packages = new Set<string>();

  packages.add("@opentelemetry/sdk-node");
  packages.add("@opentelemetry/api");
  packages.add("@opentelemetry/resources");
  packages.add("@opentelemetry/semantic-conventions");
  packages.add("@opentelemetry/sdk-metrics");
  packages.add("@opentelemetry/sdk-logs");

  if (exporterType === "otlp-grpc") {
    packages.add("@opentelemetry/exporter-trace-otlp-grpc");
    packages.add("@opentelemetry/exporter-metrics-otlp-grpc");
    packages.add("@opentelemetry/exporter-logs-otlp-grpc");
  } else if (exporterType === "otlp-http") {
    packages.add("@opentelemetry/exporter-trace-otlp-http");
    packages.add("@opentelemetry/exporter-metrics-otlp-http");
    packages.add("@opentelemetry/exporter-logs-otlp-http");
  } else {
    packages.add("@opentelemetry/sdk-trace-node");
  }

  for (const lib of projectInfo.libraries) {
    packages.add(lib.otelPackage);
  }
  for (const lib of extraLibraries) {
    packages.add(lib.otelPackage);
  }

  return Array.from(packages);
}

export function getNodeRequireFlag(instrumentationPath: string): string {
  return `--require ./${instrumentationPath}`;
}

export function getNodeImportFlag(instrumentationPath: string): string {
  return `--import ./${instrumentationPath}`;
}
