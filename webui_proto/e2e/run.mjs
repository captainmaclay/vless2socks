#!/usr/bin/env node
// Runner: node run.mjs [--project ui|api] [--shard i/N] [--grep re] [--list] [extra playwright args]
// Headless only; servers are started/stopped by Playwright webServer (process tree killed on exit).
import { spawnSync } from "node:child_process";
import path from "node:path";

const HERE = import.meta.dirname;
const argv = process.argv.slice(2);
const pass = [];
let projects = "ui,api";
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  const val = () => (a.includes("=") ? a.split("=").slice(1).join("=") : argv[++i]);
  if (a.startsWith("--project")) projects = val();
  else if (a.startsWith("--shard")) pass.push(`--shard=${val()}`);
  else if (a.startsWith("--grep")) pass.push(`--grep=${val()}`);
  else pass.push(a);
}
for (const p of projects.split(",")) pass.push(`--project=${p}`);
const cli = path.join(HERE, "node_modules", "@playwright", "test", "cli.js");
const r = spawnSync(process.execPath, [cli, "test", ...pass], {
  cwd: HERE,
  stdio: "inherit",
  env: { ...process.env, E2E_PROJECTS: projects, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1", NO_PROXY: "*", no_proxy: "*" },
});
process.exit(r.status ?? 1);
