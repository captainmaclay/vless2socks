import { defineConfig } from "@playwright/test";
import os from "node:os";
import path from "node:path";

/**
 * Two suites:
 *   ui  - frontend/dist served by `vite preview` on :5181 (strict), mock mode (?mock=1)
 *   api - backend in SANDBOX mode on :8770 (own temp data dir), API smoke + live UI over real SSE
 * Headless Chrome from the system install (channel "chrome"), no browser download.
 * E2E_PROJECTS=ui|api|ui,api (set by run.mjs) picks which servers are started.
 */
const HERE = import.meta.dirname;
const PROTO = path.resolve(HERE, "..");
const FRONT = path.join(PROTO, "frontend");
const PY = path.join(PROTO, ".venv", "Scripts", "python.exe");
const projects = (process.env.E2E_PROJECTS || "ui,api").split(",");
export const UI_PORT = Number(process.env.E2E_UI_PORT || 5181);
export const API_PORT = Number(process.env.E2E_API_PORT || 8770); // parallel agents: own ports (8781-8789)
const workers = Number(process.env.E2E_WORKERS) || Math.max(1, Math.min(os.cpus().length - 1, 6)); // run_shards.mjs: 1 per shard

const servers = [];
if (projects.includes("ui"))
  servers.push({
    command: `node "${path.join(FRONT, "node_modules", "vite", "bin", "vite.js")}" preview --port ${UI_PORT} --strictPort --host 127.0.0.1${process.env.WEBUI_DIST ? ` --outDir "${process.env.WEBUI_DIST}"` : ""}`,
    cwd: FRONT,
    url: `http://127.0.0.1:${UI_PORT}/`,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: "ignore" as const,
    stderr: "pipe" as const,
  });
if (projects.includes("api") || projects.includes("main"))
  servers.push({
    command: `"${PY}" "${path.join(PROTO, "backend", "app_window.py")}" --mode sandbox --server-only --port ${API_PORT}`,
    cwd: PROTO,
    url: `http://127.0.0.1:${API_PORT}/api/state`,
    reuseExistingServer: false,
    timeout: 60_000,
    // run_shards.mjs passes PROTO_DATA_DIR: an own sandbox per shard
    env: { PROTO_DATA_DIR: process.env.PROTO_DATA_DIR || path.join(HERE, ".data", `sandbox-${process.pid}`), PYTHONIOENCODING: "utf-8", NO_PROXY: "*",
      ...(process.env.WEBUI_DIST ? { WEBUI_DIST: process.env.WEBUI_DIST } : {}) },
    stdout: "ignore" as const,
    stderr: "pipe" as const,
  });

export default defineConfig({
  testDir: "./tests",
  fullyParallel: true,
  workers,
  retries: 0,
  timeout: 30_000,
  expect: { timeout: 7_000 },
  reporter: [["list"], ["json", { outputFile: process.env.E2E_JSON || "test-results/results.json" }]],
  outputDir: process.env.E2E_OUTPUT_DIR || "test-results/artifacts",   // parallel runs: each its own folder
  use: {
    channel: "chrome",
    headless: true,
    viewport: { width: 1400, height: 900 },
    locale: "ru-RU",
    trace: "retain-on-failure",
    screenshot: "off",
    launchOptions: { args: ["--no-proxy-server"] },
  },
  projects: [
    { name: "ui", testMatch: /ui\..*\.spec\.ts/, use: { baseURL: `http://127.0.0.1:${UI_PORT}` } },
    { name: "api", testMatch: /api\..*\.spec\.ts/, use: { baseURL: `http://127.0.0.1:${API_PORT}` } },
    // the main window shell over the SANDBOX backend (no in-browser mock): tests/main.<tab>.spec.ts
    // workers 1: the specs share one sandbox and some reset all of it in beforeEach
    { name: "main", testMatch: /main\..*\.spec\.ts/, workers: 1, use: { baseURL: `http://127.0.0.1:${API_PORT}` } },
  ].filter((p) => projects.includes(p.name)),
  webServer: process.env.E2E_NO_SERVERS ? [] : servers, // E2E_NO_SERVERS=1: servers already running
});
