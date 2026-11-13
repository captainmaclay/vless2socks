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
export const UI_PORT = 5181;
export const API_PORT = 8770;
const workers = Math.max(1, Math.min(os.cpus().length - 1, 6));

const servers = [];
if (projects.includes("ui"))
  servers.push({
    command: `node "${path.join(FRONT, "node_modules", "vite", "bin", "vite.js")}" preview --port ${UI_PORT} --strictPort --host 127.0.0.1`,
    cwd: FRONT,
    url: `http://127.0.0.1:${UI_PORT}/`,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: "ignore" as const,
    stderr: "pipe" as const,
  });
if (projects.includes("api"))
  servers.push({
    command: `"${PY}" "${path.join(PROTO, "backend", "app_window.py")}" --mode sandbox --server-only --port ${API_PORT}`,
    cwd: PROTO,
    url: `http://127.0.0.1:${API_PORT}/api/state`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: { PROTO_DATA_DIR: path.join(HERE, ".data", `sandbox-${process.pid}`), PYTHONIOENCODING: "utf-8", NO_PROXY: "*" },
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
  reporter: [["list"], ["json", { outputFile: "test-results/results.json" }]],
  outputDir: "test-results/artifacts",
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
  ].filter((p) => projects.includes(p.name)),
  webServer: process.env.E2E_NO_SERVERS ? [] : servers, // E2E_NO_SERVERS=1: servers already running
});
