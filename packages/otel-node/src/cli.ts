#!/usr/bin/env node

import { Command } from "commander";
import * as fs from "node:fs";
import * as path from "node:path";
import { execSync } from "node:child_process";
import { detectProject, type ProjectInfo } from "./detector.js";
import {
  generateInstrumentation,
  getRequiredPackages,
  type GeneratorOptions,
} from "./generator.js";
import { runAgent } from "./agent.js";
import { detectGrafana, formatGateRefusal, type GrafanaVerdict, type GrafanaExporter } from "./grafana.js";
import { runCodemods, type FileReport } from "./codemods.js";
import { aiAutoInstrumentations } from "./ai.js";

const EXIT_NOT_GRAFANA = 2;

const program = new Command();

program
  .name("otel-node")
  .description(
    "AI agent that auto-instruments any Node.js backend with OpenTelemetry"
  )
  .version("0.5.0");

// ── Shared steps ────────────────────────────────────────────────────────────

// chalk is ESM-only and loaded with a dynamic import, so keep its type loose here.
type Chalk = any;

function loadProject(chalk: Chalk, projectDir: string): ProjectInfo {
  try {
    return detectProject(projectDir);
  } catch (err: unknown) {
    console.error(chalk.red(`  ${(err as Error).message}`));
    process.exit(1);
  }
}

/**
 * The Grafana gate. Prints the verdict and evidence. Exits non-zero (before
 * anything is written) when the repo is not a Grafana stack, unless --force.
 */
function runGrafanaGate(chalk: Chalk, projectDir: string, force: boolean): GrafanaVerdict {
  const verdict = detectGrafana(projectDir);

  if (!verdict.isGrafana) {
    if (force) {
      console.log(chalk.yellow(`  No Grafana stack detected (score ${verdict.score}/${verdict.threshold}); continuing because of --force.\n`));
      return verdict;
    }
    console.log(chalk.red(formatGateRefusal(verdict, projectDir)));
    console.log("");
    process.exit(EXIT_NOT_GRAFANA);
  }

  console.log(chalk.bold(`  Grafana stack detected`) + chalk.dim(` (score ${verdict.score}, needs ${verdict.threshold})`));
  for (const item of verdict.evidence) {
    console.log(chalk.dim(`    + [${item.signal}] ${item.detail} (${item.file}, +${item.weight})`));
  }
  if (verdict.exporter) {
    console.log(`  Exporter: ${chalk.cyan(verdict.exporter.kind)} → ${chalk.cyan(verdict.exporter.endpoint)} (OTLP HTTP)`);
    if (verdict.exporter.authEnvVars.length > 0) {
      console.log(`  Auth env vars: ${chalk.cyan(verdict.exporter.authEnvVars.join(", "))} (placeholders only)`);
    }
    for (const note of verdict.exporter.notes) console.log(chalk.dim(`    ${note}`));
  }
  console.log("");
  return verdict;
}

function printReports(chalk: Chalk, reports: FileReport[]): void {
  if (reports.length === 0) {
    console.log(chalk.green("  Nothing to change: already instrumented."));
    return;
  }
  console.log(chalk.bold("  Files and lines touched:"));
  for (const report of reports) {
    let suffix = "";
    if (report.created) suffix = chalk.dim(" (new file)");
    else if (report.backup) suffix = chalk.dim(` (backup: ${report.backup})`);
    console.log(`    ${chalk.cyan(report.file)}${suffix}`);
    for (const edit of report.edits) {
      const line = `L${edit.line}`.padEnd(6);
      const kind = edit.kind.padEnd(16);
      console.log(`      ${line} ${kind} ${edit.detail}`);
    }
  }
  let total = 0;
  for (const report of reports) total += report.edits.length;
  console.log(chalk.dim(`\n  ${total} edit(s) in ${reports.length} file(s).`));
}

/** Append missing env var NAMES (placeholder values only) to .env.example. Never touches .env. */
function updateEnvExample(
  projectDir: string,
  exporter: GrafanaExporter,
  serviceName: string,
  dryRun: boolean
): FileReport | null {
  const file = path.join(projectDir, ".env.example");
  let current = "";
  const existed = fs.existsSync(file);
  if (existed) current = fs.readFileSync(file, "utf-8");

  const wanted: Array<[string, string]> = [
    ["OTEL_EXPORTER_OTLP_ENDPOINT", exporter.endpoint],
    ["OTEL_SERVICE_NAME", serviceName],
  ];
  for (const name of exporter.authEnvVars) wanted.push([name, ""]);

  const missing: Array<[string, string]> = [];
  for (const [name, value] of wanted) {
    const present = new RegExp(`^\\s*(export\\s+)?${name}\\s*=`, "m").test(current);
    if (!present) missing.push([name, value]);
  }
  if (missing.length === 0) return null;

  let addition = "";
  if (current.length > 0 && !current.endsWith("\n")) addition += "\n";
  addition += "\n# OpenTelemetry → Grafana (added by @rgraph/otel-node). Placeholders only; keep real values out of git.\n";
  for (const [name, value] of missing) addition += `${name}=${value}\n`;

  const updated = current + addition;
  if (!dryRun) {
    if (existed && !fs.existsSync(file + ".bak")) fs.copyFileSync(file, file + ".bak");
    fs.writeFileSync(file, updated, "utf-8");
  }

  // The new names are the last lines of the file.
  const totalLines = updated.split("\n").length - 1;
  const edits = [];
  for (let i = 0; i < missing.length; i++) {
    const line = totalLines - missing.length + 1 + i;
    edits.push({ line, kind: "env-placeholder", detail: missing[i][0] });
  }
  return {
    file: ".env.example",
    edits,
    backup: existed ? ".env.example.bak" : null,
    created: !existed,
  };
}

function getApiKeys(): { rocketgraphToken?: string; anthropicKey?: string } {
  return {
    rocketgraphToken: process.env.ROCKETGRAPH_API_KEY,
    anthropicKey: process.env.ANTHROPIC_API_KEY, // internal/dev only
  };
}

// ── init ────────────────────────────────────────────────────────────────────

program
  .command("init")
  .description("Detect a Grafana stack, then write OpenTelemetry instrumentation that exports to it")
  .option("-d, --dir <path>", "Project directory", process.cwd())
  .option("--legacy", "Use template-based generator instead of AI agent")
  .option("-e, --endpoint <url>", "OTLP endpoint URL (legacy mode; default: the detected Grafana endpoint)")
  .option("-n, --service-name <name>", "Service name for traces (legacy mode)")
  .option("-t, --exporter <type>", "Exporter type: otlp-http, otlp-grpc, console (legacy mode)", "otlp-http")
  .option("--dry-run", "Show what would be done without making changes (legacy mode)")
  .option("--skip-install", "Skip package installation (legacy mode)")
  .option("--force", "Skip the Grafana detection gate")
  .option("--ai", "Also register GenAI auto-instrumentations for detected LLM SDKs")
  .action(async (opts) => {
    const { default: chalk } = await import("chalk");
    const { default: ora } = await import("ora");
    const projectDir = path.resolve(opts.dir);

    console.log("");
    console.log(chalk.bold("🔭 @rgraph/otel-node"));
    console.log(chalk.dim(opts.legacy ? "Template mode: deterministic, no LLM\n" : "AI agent: reads your code, writes the right instrumentation\n"));

    const projectInfo = loadProject(chalk, projectDir);
    const verdict = runGrafanaGate(chalk, projectDir, Boolean(opts.force));
    const aiLibraries = opts.ai ? aiAutoInstrumentations(projectInfo) : [];

    // ── Agent mode (default) ──────────────────────────────────────────
    if (!opts.legacy) {
      const keys = getApiKeys();
      if (!keys.rocketgraphToken && !keys.anthropicKey) {
        console.log(chalk.red("  Missing ROCKETGRAPH_API_KEY environment variable.\n"));
        console.log(chalk.dim("  Get your key at https://rocketgraph.app/settings"));
        console.log(chalk.dim("  Or run with --legacy for template mode (no AI).\n"));
        process.exit(1);
      }

      const spinner = ora("Agent is reading your project...").start();
      const logs: string[] = [];
      try {
        const summary = await runAgent({
          projectDir,
          rocketgraphToken: keys.rocketgraphToken,
          anthropicKey: keys.anthropicKey,
          grafana: verdict.exporter,
          ai: Boolean(opts.ai),
          aiSdks: projectInfo.aiSdks,
          log: (msg) => {
            logs.push(msg);
            spinner.text = msg.trim();
          },
        });
        spinner.succeed("Instrumentation complete");
        console.log("");
        for (const l of logs) console.log(chalk.dim(l));
        console.log("");
        console.log(summary);
        console.log("");
      } catch (err: unknown) {
        spinner.fail("Agent failed");
        console.error(chalk.red((err as Error).message));
        console.log(chalk.dim("\n  Try --legacy mode as a fallback.\n"));
        process.exit(1);
      }
      return;
    }

    // ── Legacy template mode ──────────────────────────────────────────
    console.log(chalk.bold("  Detected:"));
    console.log(`    Framework:       ${chalk.cyan(projectInfo.framework)}`);
    console.log(`    Language:        ${chalk.cyan(projectInfo.language)} (${projectInfo.moduleType})`);
    console.log(`    Package Manager: ${chalk.cyan(projectInfo.packageManager)}`);
    console.log(`    Libraries:       ${chalk.cyan(projectInfo.libraries.map((l) => l.name).join(", "))}`);
    if (opts.ai) {
      const sdkNames = projectInfo.aiSdks.map((s) => s.pkg).join(", ") || "none";
      console.log(`    LLM SDKs:        ${chalk.cyan(sdkNames)}`);
    }
    console.log(`    Instrumentation: ${chalk.cyan(projectInfo.instrumentationPath)}`);
    if (projectInfo.hasExistingOtel) {
      console.log(chalk.yellow("\n  ⚠ Existing OpenTelemetry packages detected. Will merge configuration."));
    }
    console.log("");

    const serviceName = opts.serviceName || getServiceNameFromPkg(projectDir) || "my-service";
    const exporterType = opts.exporter as "otlp-grpc" | "otlp-http" | "console";

    let grafana: GrafanaExporter | null = verdict.exporter;
    if (grafana && opts.endpoint) {
      grafana = { ...grafana, endpoint: opts.endpoint };
    }

    const generatorOpts: GeneratorOptions = {
      endpoint: opts.endpoint || "http://localhost:4318",
      serviceName,
      exporterType,
      projectInfo,
      grafana,
      extraLibraries: aiLibraries,
    };

    const instrumentationCode = generateInstrumentation(generatorOpts);
    const instrumentationFullPath = path.join(projectDir, projectInfo.instrumentationPath);
    const packages = getRequiredPackages(projectInfo, exporterType, aiLibraries);

    if (opts.dryRun) {
      console.log(chalk.bold("  Generated instrumentation file:"));
      console.log(chalk.dim(`  → ${projectInfo.instrumentationPath}`));
      console.log("");
      console.log(chalk.dim(instrumentationCode));
      console.log("");
      console.log(chalk.bold("  Packages to install:"));
      for (const pkg of packages) console.log(`    ${chalk.green("+")} ${pkg}`);
      console.log("");
      return;
    }

    const reports: FileReport[] = [];
    let current: string | null = null;
    if (fs.existsSync(instrumentationFullPath)) current = fs.readFileSync(instrumentationFullPath, "utf-8");

    if (current === instrumentationCode) {
      console.log(chalk.green(`  ${projectInfo.instrumentationPath} is already up to date.`));
    } else {
      if (current !== null) {
        fs.copyFileSync(instrumentationFullPath, instrumentationFullPath + ".bak");
      }
      fs.mkdirSync(path.dirname(instrumentationFullPath), { recursive: true });
      fs.writeFileSync(instrumentationFullPath, instrumentationCode, "utf-8");
      reports.push({
        file: projectInfo.instrumentationPath,
        edits: [{ line: 1, kind: "instrumentation", detail: `${instrumentationCode.split("\n").length} lines (SDK, exporters, ${projectInfo.libraries.length + aiLibraries.length} instrumentations)` }],
        backup: current !== null ? projectInfo.instrumentationPath + ".bak" : null,
        created: current === null,
      });
    }

    if (grafana) {
      const envReport = updateEnvExample(projectDir, grafana, serviceName, false);
      if (envReport) reports.push(envReport);
    }
    if (reports.length > 0) printReports(chalk, reports);
    console.log("");

    if (!opts.skipInstall) {
      const installSpinner = ora(`Installing ${packages.length} OpenTelemetry packages...`).start();
      const installCmd = getInstallCommand(projectInfo.packageManager, packages);
      try {
        execSync(installCmd, { cwd: projectDir, stdio: "pipe" });
        installSpinner.succeed(`Installed ${packages.length} packages`);
      } catch (err: unknown) {
        installSpinner.fail("Failed to install packages");
        console.error(chalk.red((err as Error).message));
        console.log(chalk.dim(`\n  Run manually:\n  ${installCmd}\n`));
      }
    }

    console.log("");
    console.log(chalk.bold("  ✅ Done! Next steps:\n"));
    if (projectInfo.framework === "nextjs") {
      console.log(`  Next.js will auto-load ${chalk.cyan(projectInfo.instrumentationPath)}`);
    } else if (projectInfo.language === "typescript") {
      console.log(`  Load it first: ${chalk.dim(`node --import ./dist/instrumentation.js your-app.js`)} or ${chalk.dim(`tsx --import ./${projectInfo.instrumentationPath} your-app.ts`)}`);
    } else if (projectInfo.moduleType === "module") {
      console.log(`  Load it first: ${chalk.dim(`node --import ./${projectInfo.instrumentationPath} your-app.js`)}`);
    } else {
      console.log(`  Load it first: ${chalk.dim(`node --require ./${projectInfo.instrumentationPath} your-app.js`)}`);
    }
    console.log(`  Then run ${chalk.cyan("otel-node instrument --legacy" + (opts.ai ? " --ai" : ""))} to add spans at routes, outbound calls, DB, queues, jobs and error handlers.`);
    console.log("");
  });

// ── instrument ──────────────────────────────────────────────────────────────

program
  .command("instrument")
  .description("Add spans, attributes and error recording at the important places in your code")
  .option("-d, --dir <path>", "Project directory", process.cwd())
  .option("--legacy", "Deterministic pattern-based edits only (no LLM)")
  .option("--ai", "Also instrument LLM calls, tools and agent loops (GenAI conventions + agent.* metrics)")
  .option("--force", "Skip the Grafana detection gate")
  .option("--dry-run", "Show what would change without writing files")
  .action(async (opts) => {
    const { default: chalk } = await import("chalk");
    const { default: ora } = await import("ora");
    const projectDir = path.resolve(opts.dir);
    const ai = Boolean(opts.ai);

    console.log("");
    console.log(chalk.bold("🔭 @rgraph/otel-node instrument") + (ai ? chalk.magenta(" --ai") : ""));
    console.log(chalk.dim(opts.legacy ? "Deterministic mode: pattern-based, idempotent edits\n" : "AI agent: deterministic pass, then an agent covers what patterns missed\n"));

    const projectInfo = loadProject(chalk, projectDir);
    const verdict = runGrafanaGate(chalk, projectDir, Boolean(opts.force));

    if (!opts.legacy) {
      const keys = getApiKeys();
      if (!keys.rocketgraphToken && !keys.anthropicKey) {
        console.log(chalk.red("  Missing ROCKETGRAPH_API_KEY environment variable.\n"));
        console.log(chalk.dim("  Get your key at https://rocketgraph.app/settings, or run with --legacy.\n"));
        process.exit(1);
      }
    }

    // Deterministic pass (both modes).
    const result = runCodemods({ projectDir, info: projectInfo, ai, dryRun: Boolean(opts.dryRun) });
    if (opts.dryRun) console.log(chalk.yellow("  Dry run: nothing written.\n"));
    printReports(chalk, result.reports);
    if (!ai && projectInfo.aiSdks.length > 0) {
      console.log(chalk.dim(`\n  LLM SDKs found (${projectInfo.aiSdks.map((s) => s.pkg).join(", ")}); AI code left untouched. Re-run with --ai to instrument it.`));
    }
    console.log("");

    if (opts.legacy || opts.dryRun) return;

    const keys = getApiKeys();
    const spinner = ora("Agent is analyzing your code...").start();
    const logs: string[] = [];
    try {
      const { runInstrumentAgent } = await import("./agent.js");
      const summary = await runInstrumentAgent({
        projectDir,
        rocketgraphToken: keys.rocketgraphToken,
        anthropicKey: keys.anthropicKey,
        grafana: verdict.exporter,
        ai,
        aiSdks: projectInfo.aiSdks,
        log: (msg) => {
          logs.push(msg);
          spinner.text = msg.trim();
        },
      });
      spinner.succeed("Instrumentation complete");
      console.log("");
      for (const l of logs) console.log(chalk.dim(l));
      console.log("");
      console.log(summary);
      console.log("");
    } catch (err: unknown) {
      spinner.fail("Agent failed");
      console.error(chalk.red((err as Error).message));
      process.exit(1);
    }
  });

// ── detect ──────────────────────────────────────────────────────────────────

program
  .command("detect")
  .description("Show detected project info and the Grafana verdict without making changes")
  .option("-d, --dir <path>", "Project directory", process.cwd())
  .action(async (opts) => {
    const { default: chalk } = await import("chalk");
    const projectDir = path.resolve(opts.dir);

    try {
      const info = detectProject(projectDir);
      const grafana = detectGrafana(projectDir);
      console.log(JSON.stringify({ ...info, grafana }, null, 2));
    } catch (err: unknown) {
      console.error(chalk.red((err as Error).message));
      process.exit(1);
    }
  });

// ── uninstall ───────────────────────────────────────────────────────────────

program
  .command("uninstall")
  .description("Remove the generated instrumentation file and its backup")
  .option("-d, --dir <path>", "Project directory", process.cwd())
  .action(async (opts) => {
    const { default: chalk } = await import("chalk");
    const { default: ora } = await import("ora");
    const projectDir = path.resolve(opts.dir);

    console.log("");
    console.log(chalk.bold("🔭 @rgraph/otel-node — uninstall"));
    console.log("");

    let instrumentationPath = "instrumentation.ts";
    try {
      instrumentationPath = detectProject(projectDir).instrumentationPath;
    } catch {
      // fall back to the default path
    }

    const candidates = [
      instrumentationPath,
      instrumentationPath + ".bak",
      instrumentationPath.replace(/\.ts$/, ".js"),
      instrumentationPath.replace(/\.ts$/, ".js") + ".bak",
    ];

    let removed = 0;
    for (const file of candidates) {
      const fullPath = path.join(projectDir, file);
      if (fs.existsSync(fullPath)) {
        const spinner = ora(`Removing ${file}...`).start();
        fs.unlinkSync(fullPath);
        spinner.succeed(`Removed ${file}`);
        removed++;
      }
    }

    if (removed === 0) {
      console.log(chalk.yellow("  No instrumentation files found to remove."));
    } else {
      console.log("");
      console.log(chalk.bold("  ✅ Instrumentation removed."));
      console.log(chalk.dim("  OTel packages were left installed — remove them manually if needed."));
      console.log(chalk.dim("  Code edits from `instrument` are not reverted; restore the *.bak files to undo them."));
    }
    console.log("");
  });

function getServiceNameFromPkg(projectDir: string): string | null {
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(projectDir, "package.json"), "utf-8"));
    return pkg.name || null;
  } catch {
    return null;
  }
}

function getInstallCommand(packageManager: string, packages: string[]): string {
  const pkgList = packages.join(" ");
  switch (packageManager) {
    case "yarn":
      return `yarn add ${pkgList}`;
    case "pnpm":
      return `pnpm add ${pkgList}`;
    case "bun":
      return `bun add ${pkgList}`;
    default:
      return `npm install ${pkgList}`;
  }
}

program.parse();
