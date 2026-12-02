/**
 * grafana.ts — decide whether a repo ships its telemetry to a Grafana stack.
 *
 * Every signal found adds to a score; the repo counts as "Grafana" when the
 * score reaches GRAFANA_THRESHOLD. The verdict also says where the OTLP
 * exporter should point (Grafana Cloud gateway, Alloy, otel-lgtm, ...) and
 * which env var names carry the auth. Secret values are never read into the
 * verdict: from env files we keep variable NAMES only.
 */

import * as fs from "node:fs";
import * as path from "node:path";

export const GRAFANA_THRESHOLD = 3;

export interface GrafanaEvidence {
  signal: string;
  file: string;
  detail: string;
  weight: number;
}

export type GrafanaTargetKind =
  | "grafana-cloud"
  | "alloy"
  | "otel-lgtm"
  | "grafana-agent"
  | "otel-collector"
  | "tempo"
  | "env"
  | "unknown";

export interface GrafanaExporter {
  kind: GrafanaTargetKind;
  /** OTLP HTTP base URL; the SDK appends /v1/traces, /v1/metrics, /v1/logs. */
  endpoint: string;
  protocol: "http/protobuf";
  /** "basic" = Grafana Cloud Basic auth built from the two env vars below. */
  authScheme: "basic" | "none";
  /** Env var NAMES (never values) the generated code reads for auth. */
  authEnvVars: string[];
  notes: string[];
}

export interface GrafanaVerdict {
  isGrafana: boolean;
  score: number;
  threshold: number;
  evidence: GrafanaEvidence[];
  checked: string[];
  exporter: GrafanaExporter | null;
}

export const GRAFANA_CHECKS: string[] = [
  "docker-compose / compose files for grafana, loki, tempo, mimir, alloy, grafana-agent, otel-lgtm, pyroscope images",
  "Kubernetes manifests and Helm charts/values for the same images and the grafana.github.io/helm-charts repo",
  "OTLP endpoints or URLs pointing at Grafana Cloud (*.grafana.net, otlp-gateway-*)",
  "GRAFANA_* / LOKI_* / TEMPO_* / MIMIR_* / ALLOY_* env var names in .env.example, .env and config files",
  "Grafana provisioning directories (provisioning/datasources, provisioning/dashboards)",
  "Alloy / Grafana Agent config files (*.alloy, *.river, agent.yaml)",
  "@grafana/faro-* dependencies in package.json files",
  "Prometheus scrape configs (only counted alongside another Grafana signal)",
];

const SKIP_DIRS = new Set([
  "node_modules",
  ".git",
  "dist",
  "build",
  ".next",
  ".nuxt",
  "coverage",
  ".turbo",
  ".cache",
  ".tmp",
  "vendor",
]);

const MAX_FILES = 4000;
const MAX_DEPTH = 6;
const MAX_FILE_BYTES = 256 * 1024;

const TEXT_EXTENSIONS = new Set([
  ".yml",
  ".yaml",
  ".json",
  ".toml",
  ".alloy",
  ".river",
  ".js",
  ".cjs",
  ".mjs",
  ".ts",
  ".tf",
  ".hcl",
  ".conf",
  ".ini",
  ".properties",
]);

const IMAGE_PATTERN =
  /image:\s*["']?((?:[\w.-]+\/)*grafana\/(grafana-oss|grafana-enterprise|grafana|loki|tempo|mimir|alloy|agent|otel-lgtm|pyroscope|promtail)(?::[\w.-]+)?(?:@[\w:]+)?)/g;

const GRAFANA_NET_URL = /https?:\/\/(?:[^\s"'`@\/]+@)?([a-z0-9.-]*\.grafana\.net)(\/[^\s"'`]*)?/gi;

const ENV_NAME_PATTERN = /\b(GRAFANA|LOKI|TEMPO|MIMIR|ALLOY|PYROSCOPE)_[A-Z0-9_]+\b/g;

const COMPONENT_WEIGHT: Record<string, number> = {
  "otel-lgtm": 5,
  grafana: 3,
  "grafana-oss": 3,
  "grafana-enterprise": 3,
  loki: 3,
  tempo: 3,
  mimir: 3,
  alloy: 3,
  agent: 3,
  pyroscope: 2,
  promtail: 2,
};

interface ComposeService {
  name: string;
  image: string | null;
  ports: string[];
  hasBuild: boolean;
}

interface ScanState {
  evidence: GrafanaEvidence[];
  seen: Set<string>;
  grafanaCloudUrls: string[];
  envNames: Set<string>;
  otlpEndpointValues: string[];
  composeServices: ComposeService[];
  k8sComponents: Set<string>;
  prometheusFiles: string[];
}

function listFiles(root: string): string[] {
  const out: string[] = [];
  const queue: Array<{ dir: string; depth: number }> = [{ dir: root, depth: 0 }];

  while (queue.length > 0 && out.length < MAX_FILES) {
    const current = queue.shift()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(current.dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const full = path.join(current.dir, entry.name);
      if (entry.isDirectory()) {
        if (SKIP_DIRS.has(entry.name)) continue;
        if (current.depth < MAX_DEPTH) queue.push({ dir: full, depth: current.depth + 1 });
      } else if (entry.isFile()) {
        out.push(full);
      }
    }
  }
  return out;
}

function readSmall(file: string): string | null {
  try {
    const stat = fs.statSync(file);
    if (stat.size > MAX_FILE_BYTES) return null;
    return fs.readFileSync(file, "utf-8");
  } catch {
    return null;
  }
}

function addEvidence(state: ScanState, item: GrafanaEvidence): void {
  const key = `${item.signal}|${item.detail}`;
  if (state.seen.has(key)) return;
  state.seen.add(key);
  state.evidence.push(item);
}

function isEnvFile(base: string): boolean {
  return base === ".env" || base.startsWith(".env.") || base.endsWith(".env");
}

function isComposeFile(base: string): boolean {
  return /^(docker-)?compose([.-][\w.-]+)?\.ya?ml$/.test(base);
}

/** Very small YAML reader for compose `services:` blocks — enough to get name, image, ports, build. */
function parseComposeServices(text: string): ComposeService[] {
  const lines = text.split("\n");
  const services: ComposeService[] = [];
  let inServices = false;
  let serviceIndent = -1;
  let current: ComposeService | null = null;
  let inPorts = false;

  for (const rawLine of lines) {
    const line = rawLine.replace(/\s+#.*$/, "");
    if (line.trim() === "") continue;
    const indent = line.length - line.trimStart().length;
    const trimmed = line.trim();

    if (indent === 0) {
      inServices = trimmed === "services:";
      current = null;
      serviceIndent = -1;
      continue;
    }
    if (!inServices) continue;

    if (serviceIndent === -1 && /^[\w.-]+:\s*$/.test(trimmed)) {
      serviceIndent = indent;
    }

    if (indent === serviceIndent && /^[\w.-]+:\s*$/.test(trimmed)) {
      current = { name: trimmed.slice(0, -1), image: null, ports: [], hasBuild: false };
      services.push(current);
      inPorts = false;
      continue;
    }
    if (!current) continue;

    const imageMatch = trimmed.match(/^image:\s*["']?([^"'\s]+)/);
    if (imageMatch) current.image = imageMatch[1];
    if (/^build:/.test(trimmed)) current.hasBuild = true;

    if (/^ports:/.test(trimmed)) {
      inPorts = true;
      continue;
    }
    if (inPorts) {
      if (trimmed.startsWith("-")) {
        current.ports.push(trimmed.replace(/^-\s*/, "").replace(/["']/g, ""));
        continue;
      }
      inPorts = false;
    }
  }
  return services;
}

function scanFile(root: string, file: string, state: ScanState): void {
  const rel = path.relative(root, file) || path.basename(file);
  const base = path.basename(file);
  const ext = path.extname(file).toLowerCase();
  const relPosix = rel.split(path.sep).join("/");

  // Provisioning dirs are a signal by path alone.
  if (/(^|\/)provisioning\/(datasources|dashboards)\//.test(relPosix)) {
    addEvidence(state, {
      signal: "grafana-provisioning",
      file: relPosix,
      detail: "Grafana provisioning directory",
      weight: 3,
    });
  }

  const envFile = isEnvFile(base);
  const textFile = envFile || TEXT_EXTENSIONS.has(ext) || base === "Dockerfile";
  if (!textFile) return;
  if (base.endsWith(".bak")) return;

  const text = readSmall(file);
  if (text === null) return;

  // Alloy / Grafana Agent config.
  if (ext === ".alloy" || ext === ".river") {
    addEvidence(state, { signal: "alloy-config", file: relPosix, detail: "Grafana Alloy config file", weight: 3 });
  } else if (/^(grafana-)?agent(-config)?\.ya?ml$/.test(base)) {
    addEvidence(state, { signal: "grafana-agent-config", file: relPosix, detail: "Grafana Agent config file", weight: 3 });
  }

  // Container images (compose, k8s manifests, helm values).
  if (ext === ".yml" || ext === ".yaml") {
    const compose = isComposeFile(base);
    IMAGE_PATTERN.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = IMAGE_PATTERN.exec(text)) !== null) {
      const component = match[2];
      const signal = compose ? "compose-image" : "k8s-helm-image";
      addEvidence(state, {
        signal,
        file: relPosix,
        detail: match[1],
        weight: COMPONENT_WEIGHT[component] || 2,
      });
      if (!compose) state.k8sComponents.add(component);
    }

    if (/grafana\.github\.io\/helm-charts/.test(text)) {
      addEvidence(state, {
        signal: "helm-chart",
        file: relPosix,
        detail: "grafana.github.io/helm-charts repository",
        weight: 3,
      });
    }

    if (compose) {
      for (const service of parseComposeServices(text)) {
        state.composeServices.push(service);
      }
    }

    if (/^\s*scrape_configs:/m.test(text)) {
      state.prometheusFiles.push(relPosix);
    }

    if (/^\s*datasources:/m.test(text) && /^\s*apiVersion:\s*1/m.test(text)) {
      addEvidence(state, {
        signal: "grafana-provisioning",
        file: relPosix,
        detail: "Grafana datasource provisioning file",
        weight: 3,
      });
    }
  }

  // Grafana Cloud URLs anywhere (config, env, source).
  GRAFANA_NET_URL.lastIndex = 0;
  let urlMatch: RegExpExecArray | null;
  while ((urlMatch = GRAFANA_NET_URL.exec(text)) !== null) {
    const host = urlMatch[1].toLowerCase();
    const urlPath = urlMatch[2] || "";
    // Rebuild without any user:pass@ part so credentials never leave the file.
    const cleanUrl = `https://${host}${urlPath}`;
    state.grafanaCloudUrls.push(cleanUrl);
    addEvidence(state, {
      signal: "grafana-cloud-endpoint",
      file: relPosix,
      detail: host,
      weight: 5,
    });
  }

  // Env var names: env files, yaml and json config. Names only, never values.
  if (envFile || ext === ".yml" || ext === ".yaml" || ext === ".json" || ext === ".toml") {
    ENV_NAME_PATTERN.lastIndex = 0;
    const namesByPrefix = new Map<string, string[]>();
    let envMatch: RegExpExecArray | null;
    while ((envMatch = ENV_NAME_PATTERN.exec(text)) !== null) {
      const name = envMatch[0];
      const prefix = envMatch[1];
      state.envNames.add(name);
      const list = namesByPrefix.get(prefix) || [];
      if (!list.includes(name)) list.push(name);
      namesByPrefix.set(prefix, list);
    }
    for (const [prefix, names] of namesByPrefix) {
      addEvidence(state, {
        signal: "env-var-names",
        file: relPosix,
        detail: `${prefix}_*: ${names.join(", ")}`,
        weight: 2,
      });
    }
  }

  // OTLP endpoint values (a URL is not a secret; we still drop any userinfo).
  if (envFile || ext === ".yml" || ext === ".yaml") {
    const endpointPattern = /OTEL_EXPORTER_OTLP_ENDPOINT\s*[=:]\s*["']?(https?:\/\/[^\s"'#]+)/g;
    let endpointMatch: RegExpExecArray | null;
    while ((endpointMatch = endpointPattern.exec(text)) !== null) {
      const value = endpointMatch[1].replace(/\/\/[^@/]+@/, "//");
      state.otlpEndpointValues.push(value);
    }
  }

  // Faro (Grafana frontend observability).
  if (base === "package.json") {
    try {
      const pkg = JSON.parse(text);
      const fields = ["dependencies", "devDependencies", "peerDependencies"];
      for (const field of fields) {
        const section = pkg[field];
        if (!section || typeof section !== "object") continue;
        for (const name of Object.keys(section)) {
          if (name.startsWith("@grafana/faro-")) {
            addEvidence(state, { signal: "faro-dependency", file: relPosix, detail: name, weight: 3 });
          }
        }
      }
    } catch {
      // not valid JSON; ignore
    }
  }
}

function pickAuthEnvNames(envNames: Set<string>): string[] {
  let instanceVar = "GRAFANA_CLOUD_INSTANCE_ID";
  let tokenVar = "GRAFANA_CLOUD_API_TOKEN";
  for (const name of envNames) {
    if (!name.startsWith("GRAFANA")) continue;
    if (/ADMIN/.test(name)) continue;
    if (/(INSTANCE_ID|INSTANCE|USER|USERNAME|OTLP_ID)$/.test(name)) instanceVar = name;
    if (/(TOKEN|API_KEY|APIKEY|OTLP_KEY)$/.test(name)) tokenVar = name;
  }
  return [instanceVar, tokenVar];
}

function collectorKind(image: string | null): GrafanaTargetKind | null {
  if (!image) return null;
  if (/grafana\/alloy/.test(image)) return "alloy";
  if (/grafana\/otel-lgtm/.test(image)) return "otel-lgtm";
  if (/grafana\/agent/.test(image)) return "grafana-agent";
  if (/opentelemetry-collector/.test(image)) return "otel-collector";
  if (/grafana\/tempo/.test(image)) return "tempo";
  return null;
}

const COLLECTOR_PREFERENCE: GrafanaTargetKind[] = ["alloy", "otel-lgtm", "grafana-agent", "otel-collector", "tempo"];

function chooseExporter(state: ScanState): GrafanaExporter {
  // 1. Grafana Cloud.
  if (state.grafanaCloudUrls.length > 0) {
    const authEnvVars = pickAuthEnvNames(state.envNames);
    let endpoint = "https://otlp-gateway-REPLACE-REGION.grafana.net/otlp";
    const notes: string[] = [];
    let found = false;
    for (const url of state.grafanaCloudUrls) {
      const host = new URL(url).host;
      if (host.startsWith("otlp-gateway-")) {
        endpoint = `https://${host}/otlp`;
        found = true;
        break;
      }
    }
    if (!found) {
      notes.push(
        "Found Grafana Cloud hosts but no otlp-gateway-* URL. Set OTEL_EXPORTER_OTLP_ENDPOINT to your stack's OTLP gateway (Grafana Cloud portal > OpenTelemetry)."
      );
    }
    notes.push(
      `Auth: Basic base64(${authEnvVars[0]}:${authEnvVars[1]}). Put the values in your secret store, not in the repo.`
    );
    return { kind: "grafana-cloud", endpoint, protocol: "http/protobuf", authScheme: "basic", authEnvVars, notes };
  }

  // 2. A collector-ish service in docker compose.
  const appInCompose = state.composeServices.some((s) => s.hasBuild);
  for (const kind of COLLECTOR_PREFERENCE) {
    const service = state.composeServices.find((s) => collectorKind(s.image) === kind);
    if (!service) continue;
    const published = service.ports.some((p) => /(^|:)4318(:|$)/.test(p));
    let endpoint = `http://${service.name}:4318`;
    const notes: string[] = [];
    if (!appInCompose && published) {
      endpoint = "http://localhost:4318";
      notes.push(`Compose service "${service.name}" publishes 4318; inside compose use http://${service.name}:4318.`);
    } else {
      notes.push(`Compose service "${service.name}" (${service.image}) receives OTLP HTTP on 4318.`);
    }
    if (kind === "tempo") {
      notes.push("Only Tempo accepts OTLP here, so traces arrive but metrics/logs need Alloy or a collector.");
    }
    return { kind, endpoint, protocol: "http/protobuf", authScheme: "none", authEnvVars: [], notes };
  }

  // 3. Kubernetes / Helm.
  if (state.k8sComponents.has("alloy") || state.k8sComponents.has("agent")) {
    return {
      kind: state.k8sComponents.has("alloy") ? "alloy" : "grafana-agent",
      endpoint: "http://alloy:4318",
      protocol: "http/protobuf",
      authScheme: "none",
      authEnvVars: [],
      notes: ["Alloy/Agent found in k8s manifests. Adjust the service DNS name (e.g. alloy.monitoring.svc:4318)."],
    };
  }

  // 4. An explicit OTLP endpoint already configured in env/compose.
  for (const value of state.otlpEndpointValues) {
    let host = "";
    try {
      host = new URL(value).hostname;
    } catch {
      continue;
    }
    // If the host is a compose service we recognise, report what it is.
    let kind: GrafanaTargetKind = "env";
    for (const service of state.composeServices) {
      const serviceKind = collectorKind(service.image);
      if (service.name === host && serviceKind) kind = serviceKind;
    }
    return {
      kind,
      endpoint: value.replace(/\/+$/, ""),
      protocol: "http/protobuf",
      authScheme: "none",
      authEnvVars: [],
      notes: [`Using the OTLP endpoint already configured in the repo (${host}).`],
    };
  }

  return {
    kind: "unknown",
    endpoint: "http://localhost:4318",
    protocol: "http/protobuf",
    authScheme: "none",
    authEnvVars: [],
    notes: ["No OTLP receiver found. Point OTEL_EXPORTER_OTLP_ENDPOINT at your Alloy or OTel collector."],
  };
}

export function detectGrafana(projectDir: string): GrafanaVerdict {
  const root = path.resolve(projectDir);
  const state: ScanState = {
    evidence: [],
    seen: new Set(),
    grafanaCloudUrls: [],
    envNames: new Set(),
    otlpEndpointValues: [],
    composeServices: [],
    k8sComponents: new Set(),
    prometheusFiles: [],
  };

  for (const file of listFiles(root)) {
    scanFile(root, file, state);
  }

  let score = 0;
  for (const item of state.evidence) score += item.weight;

  // Prometheus only counts when something Grafana is already there.
  if (score > 0) {
    for (const file of state.prometheusFiles) {
      state.evidence.push({
        signal: "prometheus-scrape-config",
        file,
        detail: "scrape_configs alongside Grafana",
        weight: 1,
      });
      score += 1;
    }
  }

  const isGrafana = score >= GRAFANA_THRESHOLD;
  let exporter: GrafanaExporter | null = null;
  if (isGrafana) exporter = chooseExporter(state);

  return {
    isGrafana,
    score,
    threshold: GRAFANA_THRESHOLD,
    evidence: state.evidence,
    checked: GRAFANA_CHECKS,
    exporter,
  };
}

/** Human-readable explanation used when the gate refuses to act. */
export function formatGateRefusal(verdict: GrafanaVerdict, projectDir: string): string {
  const lines: string[] = [];
  lines.push(`  Not a Grafana stack: ${projectDir}`);
  lines.push(`  Score ${verdict.score} (needs ${verdict.threshold}). Nothing was written.`);
  lines.push("");
  lines.push("  Checked:");
  for (const check of verdict.checked) lines.push(`    - ${check}`);
  if (verdict.evidence.length > 0) {
    lines.push("");
    lines.push("  Weak signals found (not enough on their own):");
    for (const item of verdict.evidence) {
      lines.push(`    - [${item.signal}] ${item.detail} (${item.file}, +${item.weight})`);
    }
  }
  lines.push("");
  lines.push("  Run with --force to instrument anyway.");
  return lines.join("\n");
}
