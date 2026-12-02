export { detectProject } from "./detector.js";
export type {
  ProjectInfo,
  Framework,
  Language,
  PackageManager,
  DetectedLibrary,
} from "./detector.js";

export {
  generateInstrumentation,
  getRequiredPackages,
  getNodeRequireFlag,
  getNodeImportFlag,
} from "./generator.js";
export type { GeneratorOptions } from "./generator.js";

export { detectGrafana, GRAFANA_THRESHOLD, GRAFANA_CHECKS } from "./grafana.js";
export type { GrafanaVerdict, GrafanaEvidence, GrafanaExporter, GrafanaTargetKind } from "./grafana.js";

export { runCodemods } from "./codemods.js";
export type { CodemodOptions, CodemodResult, FileReport, FileEdit } from "./codemods.js";

export { detectAiSdks, aiAutoInstrumentations } from "./ai.js";
export type { AiSdk } from "./ai.js";
