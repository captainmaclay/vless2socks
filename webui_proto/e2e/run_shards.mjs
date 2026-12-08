#!/usr/bin/env node
// Sharded runner of the NEW web UI tests (webui_proto): e2e ui/api/main + host_web unittests + backend pytest + gen_types.
//   node run_shards.mjs [--full | --affected] [--list] [--only <re>] [--jobs N] [--no-build] [--timeout <min>] [--ports lo-hi]
// Shard = one spec file (big ones split into 2-3 parts by an explicit --test-list: Playwright --shard cannot split the
// serial describe groups the main.* specs use). Every e2e shard is its own playwright process with its own servers:
// API/UI port pair from the pool (default 8800-8839 / 8840-8879, --ports lo-hi or V2S_SHARD_PORTS: first half API,
// second half UI; checked free), own PROTO_DATA_DIR sandbox, output dir and json report.
// The frontend is built ONCE into %TEMP%\v2s_shards_dist (WEBUI_DIST for the backend and for `vite preview`).
// A failed shard is re-run once alone: passed = OK* (load), failed again = FAIL. Exit 0 = ALL GREEN, 1 = FAILED, 2 = error.
// --affected: only shards touched by files changed since the last ALL GREEN (.cache/shards_manifest.json, sha1).
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";

const HERE = import.meta.dirname;                       // webui_proto/e2e
const PROTO = path.resolve(HERE, "..");                 // webui_proto
const ROOT = path.resolve(PROTO, "..");                 // vless2socks
const FRONT = path.join(PROTO, "frontend");
const CACHE = process.env.V2S_SHARDS_CACHE ? path.resolve(process.env.V2S_SHARDS_CACHE) : path.join(HERE, ".cache"); // override: self-checks of the runner
const MANIFEST = path.join(CACHE, "shards_manifest.json");
const TIMES = path.join(CACHE, "shards_times.json");
const FAIL_DIR = path.join(HERE, "test-results", "shards");
const DIST = path.join(os.tmpdir(), "v2s_shards_dist");
const PW_CLI = path.join(HERE, "node_modules", "@playwright", "test", "cli.js");
const PY_PROTO = path.join(PROTO, ".venv", "Scripts", "python.exe");
const PY_ROOT = path.join(ROOT, ".venv", "Scripts", "python.exe");
let API_PORTS = [8800, 8859], UI_PORTS = [8860, 8919];
function setPorts(spec) {                                  // "8781-8789": API 8781-8784, UI 8785-8788 (pairs = floor(n/2))
  const m = /^(\d+)-(\d+)$/.exec(String(spec).trim());
  const n = m ? Number(m[2]) - Number(m[1]) + 1 : 0;
  if (n < 2) { console.error(`bad --ports ${spec} (lo-hi, at least 2 ports)`); process.exit(2); }
  const lo = Number(m[1]), k = Math.floor(n / 2);
  [API_PORTS, UI_PORTS] = [[lo, lo + k - 1], [lo + k, lo + 2 * k - 1]];
}
if (process.env.V2S_SHARD_PORTS) setPorts(process.env.V2S_SHARD_PORTS);
// unittest modules of the web UI: host_web ops + the WEB command of the mods with a web section (profiles, apps)
const PY_WEB = /^(test_host_web_.*|test_profiles_web_api|test_apps_web)\.py$/;
const HEAVY = new Set(["main.proxies", "main.overview", "main.mods"]);
const TABS = { overview: "overview", proxies: "proxies", mods: "mods", settings: "settings", localization: "settings",
  backup: "backup", wsl: "wsl", update: "update" };

// ---------- args ----------
const opt = { mode: "full", list: false, only: null, jobs: Infinity, build: true, timeoutMin: 10 };
{
  const a = process.argv.slice(2);
  for (let i = 0; i < a.length; i++) {
    const k = a[i];
    if (k === "--full") opt.mode = "full";
    else if (k === "--affected") opt.mode = "affected";
    else if (k === "--list") opt.list = true;
    else if (k === "--no-build") opt.build = false;
    else if (k === "--only") opt.only = new RegExp(a[++i]);
    else if (k === "--jobs" || k === "-j") opt.jobs = Math.max(1, Number(a[++i]) || 1);
    else if (k === "--timeout") opt.timeoutMin = Number(a[++i]) || 10;
    else if (k === "--ports") setPorts(a[++i]);
    else if (k === "-h" || k === "--help") { console.log(fs.readFileSync(import.meta.filename, "utf8").split("\n").slice(1, 10).join("\n")); process.exit(0); }
    else { console.error(`unknown arg: ${k}`); process.exit(2); }
  }
}

const rel = (p) => path.relative(ROOT, p).split(path.sep).join("/");
const readJson = (p, d) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return d; } };
const fmtT = (s) => (s >= 60 ? `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, "0")}s` : `${s.toFixed(1)}s`);
const rmrf = (p) => { try { fs.rmSync(p, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch {} };

// ---------- plan: discover e2e tests ----------
function discover() {
  const r = spawnSync(process.execPath, [PW_CLI, "test", "--list", "--reporter=json"], {
    cwd: HERE, encoding: "utf8", maxBuffer: 64 << 20, windowsHide: true,
    env: { ...process.env, E2E_PROJECTS: "ui,api,main", E2E_NO_SERVERS: "1", PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1" },
  });
  let j;
  try { j = JSON.parse(r.stdout); } catch { console.error("playwright --list failed:\n" + r.stdout + r.stderr); process.exit(2); }
  if (j.errors?.length) { console.error("playwright --list errors:\n" + j.errors.map((e) => e.message).join("\n")); process.exit(2); }
  const files = new Map(); // file -> {project, tests: [titlePath[]]}
  const walk = (suite, file, titles) => {
    for (const sp of suite.specs || [])
      for (const t of sp.tests) {
        const f = files.get(file) || { project: t.projectName, tests: [] };
        f.tests.push([...titles, sp.title]);
        files.set(file, f);
      }
    for (const s of suite.suites || []) walk(s, file, [...titles, s.title]);
  };
  for (const s of j.suites) walk(s, s.file, []);
  return files;
}

function planShards() {
  const shards = [];
  for (const [file, { project, tests }] of discover()) {
    const key = file.replace(/\.spec\.ts$/, "");
    const n = tests.length;
    const parts = n <= 2 ? 1 : n > 12 ? 4 : n > 7 || HEAVY.has(key) ? 3 : n > 4 ? 2 : 1;
    const per = Math.ceil(n / parts);
    for (let i = 0; i < parts; i++) {
      const chunk = tests.slice(i * per, (i + 1) * per);
      if (!chunk.length) continue;
      shards.push({
        kind: "pw", key, project, file, name: parts > 1 ? `${key}#${i + 1}/${parts}` : key, tests: chunk.length,
        lines: parts > 1 ? chunk.map((t) => [`[${project}]`, file, ...t].join(" › ")) : [`[${project}] › ${file}`],
      });
    }
  }
  for (const f of fs.readdirSync(path.join(ROOT, "tests")).filter((f) => PY_WEB.test(f)).sort()) {
    const mod = f.replace(/\.py$/, "");
    shards.push({ kind: "py", key: `py.${mod}`, name: `py.${mod}`, tests: null, cwd: ROOT,
      cmd: [PY_ROOT, "-X", "utf8", "-m", "unittest", `tests.${mod}`] });
  }
  shards.push({ kind: "py", key: "pytest.test_api", name: "pytest.test_api", tests: null, cwd: PROTO,
    cmd: [PY_PROTO, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", "backend/test_api.py"] });
  shards.push({ kind: "py", key: "pytest.test_parity", name: "pytest.test_parity", tests: null, cwd: PROTO,
    cmd: [PY_PROTO, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", "backend/test_parity.py"] });
  // ⚙ «Создавать дубль цепочки» of the mod «Приложения» (main_ui/mod_apps.py on the sandbox, 19.11.2026)
  shards.push({ kind: "py", key: "pytest.test_mod_apps_clone", name: "pytest.test_mod_apps_clone", tests: null, cwd: PROTO,
    cmd: [PY_PROTO, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", "backend/test_mod_apps_clone.py"] });
  shards.push({ kind: "py", key: "gen_types", name: "gen_types --check", tests: 1, cwd: PROTO,
    cmd: [PY_PROTO, "-X", "utf8", "tools/gen_types.py", "--check"] });
  return shards;
}

// ---------- affected ----------
function trackedFiles() {
  const out = [];
  const walk = (dir, filter) => {
    if (!fs.existsSync(dir)) return;
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (["node_modules", "__pycache__", "data", "dist", ".cache", "test-results"].includes(e.name)) continue;
      const p = path.join(dir, e.name);
      if (e.isDirectory()) walk(p, filter);
      else if (!filter || filter(e.name)) out.push(p);
    }
  };
  const add = (...ps) => { for (const p of ps) if (fs.existsSync(p)) out.push(p); };
  walk(path.join(FRONT, "src"));
  add(...["package.json", "vite.config.ts", "index.html", "tsconfig.json"].map((f) => path.join(FRONT, f)));
  walk(path.join(PROTO, "backend"), (n) => n.endsWith(".py"));
  walk(path.join(ROOT, "host_web"), (n) => n.endsWith(".py"));
  walk(path.join(ROOT, "tests"), (n) => PY_WEB.test(n));
  add(path.join(ROOT, "mods", "profiles", "web_api.py"), path.join(ROOT, "mods", "apps", "apps_web.py"));
  walk(path.join(HERE, "tests"));
  add(...["playwright.config.ts", "run.mjs", "run_shards.mjs", "package.json"].map((f) => path.join(HERE, f)));
  add(path.join(PROTO, "tools", "gen_types.py"));
  return out;
}
const sha1 = (p) => crypto.createHash("sha1").update(fs.readFileSync(p)).digest("hex");
const hashAll = () => Object.fromEntries(trackedFiles().map((p) => [rel(p), sha1(p)]));

/** changed file (relative to the repo root) -> shard patterns: "ALL"; "ui.*" = key prefix; "=key" = exactly that shard;
 *  "main.<tab>" / "py.test_host_web_<tab>" = the tab's shards incl. its extra specs/modules (main.mods2, main.mods.api,
 *  py.test_host_web_overview2); any other plain key = exactly that key. */
function mapFile(f) {
  let m;
  const ALL = ["ALL"], E2E = ["E2E"];                                           // E2E = every playwright shard
  if ((m = f.match(/^webui_proto\/frontend\/src\/main\/mods\/(profiles|apps)\//))) return [`main.mod${m[1]}`];
  if ((m = f.match(/^webui_proto\/backend\/main_ui\/(?:sandbox\/)?mod_(profiles|apps)\.py$/)))
    return [`main.mod${m[1]}`, "pytest.test_parity", ...(m[1] === "apps" ? ["pytest.test_mod_apps_clone"] : [])];
  if ((m = f.match(/^webui_proto\/frontend\/src\/main\/([^/]+)\//))) return TABS[m[1]] ? [`main.${TABS[m[1]]}`] : E2E;
  if (/^webui_proto\/frontend\/src\/main\//.test(f)) return E2E;                 // api.ts, MainApp.tsx, store.ts, tabs.tsx
  if (/^webui_proto\/frontend\/src\/gen\//.test(f)) return ["E2E", "gen_types"];
  if (/^webui_proto\/frontend\/src\/(components|lib)\//.test(f)) return E2E;
  if (/^webui_proto\/frontend\/src\/(main\.tsx|index\.css)$/.test(f)) return E2E;
  if (/^webui_proto\/frontend\/(package\.json|vite\.config\.ts|index\.html|tsconfig\.json)$/.test(f)) return E2E;
  if (/^webui_proto\/e2e\/(playwright\.config\.ts|package\.json|tests\/helpers\.ts)$/.test(f)) return E2E;
  if (f === "webui_proto/e2e/run.mjs") return [];                                  // the runner does not use run.mjs
  if (/^webui_proto\/frontend\/src\//.test(f)) return ["ui.*", "api.*"];          // the chains window
  if ((m = f.match(/^webui_proto\/backend\/main_ui\/(?:sandbox\/)?([a-z_]+)\.py$/))) {
    if (m[1] === "app") return ["main.settings", "main.shell", "gen_types", "pytest.test_parity"];
    return TABS[m[1]] && m[1] !== "localization" ? [`main.${m[1]}`, "gen_types", "pytest.test_parity"] : ALL;
  }
  if (f === "webui_proto/backend/test_api.py") return ["pytest.test_api"];
  if (f === "webui_proto/backend/test_parity.py") return ["pytest.test_parity"];
  if (f === "webui_proto/backend/test_mod_apps_clone.py") return ["pytest.test_mod_apps_clone"];
  if (f === "webui_proto/backend/test_live.py") return [];
  if ((m = f.match(/^host_web\/([a-z_]+)\.py$/))) {
    const t = m[1], py = (x) => `py.test_host_web_${x}`, par = "pytest.test_parity";
    if (t === "proxies_extra") return [py("proxies"), "main.proxies", par];
    if (t === "wsl" || t === "update") return [py("backup"), py(t), `main.${t}`, par];
    if (t === "launch") return [py("launch")];
    if (t === "app") return [py("settings"), py("app"), "main.settings", "main.shell", par];
    if (TABS[t]) return [py(t), `main.${t}`, par];
    return ALL;                                                                   // __init__, nodes, unknown
  }
  if ((m = f.match(/^tests\/(test_host_web_\w+|test_profiles_web_api|test_apps_web)\.py$/))) return [`=py.${m[1]}`];
  if (f === "mods/profiles/web_api.py") return ["=py.test_profiles_web_api"];   // the mod side (live only, not in the sandbox)
  if (f === "mods/apps/apps_web.py") return ["=py.test_apps_web"];
  if ((m = f.match(/^webui_proto\/e2e\/tests\/(.+)\.spec\.ts$/))) return [`=${m[1]}`];   // only this spec (main.mods -> not main.mods2)
  if (f === "webui_proto/tools/gen_types.py") return ["gen_types"];
  return ALL;                                                                     // run_shards.mjs, server.py, app_window.py, runtime.py ...
}

function affected(shards, cur) {
  const old = readJson(MANIFEST, null);
  if (!old) { console.log("no manifest of the last ALL GREEN yet -> full run"); return { shards, changed: null }; }
  const changed = [...new Set([...Object.keys(cur), ...Object.keys(old.files)])].filter((f) => cur[f] !== old.files[f]).sort();
  const pats = new Set();
  for (const f of changed) for (const p of mapFile(f)) pats.add(p);
  // "=k" exact; "ui.*" prefix; "main.mods" / "py.test_host_web_mods" also cover main.mods2, main.mods.api, ..._mods2
  const hit = (k, kind) => pats.has("ALL") || (kind === "pw" && pats.has("E2E")) || [...pats].some((p) => p.startsWith("=") ? k === p.slice(1)
    : p.endsWith(".*") ? k.startsWith(p.slice(0, -1))
    : /^(main\.|py\.test_host_web_)/.test(p) ? new RegExp(`^${p.replace(/\./g, "\\.")}\\d*(\\.|$)`).test(k)
    : k === p);
  return { shards: shards.filter((s) => hit(s.key, s.kind)), changed: changed.map((f) => `${f}${cur[f] ? (old.files[f] ? "" : " (new)") : " (deleted)"} -> ${mapFile(f).join(", ") || "-"}`) };
}

// ---------- ports / processes ----------
function portFree(port) {
  return new Promise((res) => {
    const s = net.createServer();
    s.once("error", () => res(false));
    s.listen({ port, host: "127.0.0.1", exclusive: true }, () => s.close(() => {
      const c = net.connect({ port, host: "127.0.0.1" });
      const done = (free) => { c.destroy(); res(free); };
      c.once("connect", () => done(false));
      c.once("error", () => done(true));
      c.setTimeout(300, () => done(true));
    }));
  });
}
const usedSlots = new Set(), touchedSlots = new Set();
let nextSlot = 0;                                          // round-robin: a just-freed slot (server still exiting) goes last
async function takeSlot() {
  const n = API_PORTS[1] - API_PORTS[0] + 1;
  for (let i = 0; i < n; i++) {
    const k = (nextSlot + i) % n;
    if (usedSlots.has(k)) continue;
    usedSlots.add(k);                                      // reserve BEFORE the async checks: parallel takers must not get the same pair
    if ((await portFree(API_PORTS[0] + k)) && (await portFree(UI_PORTS[0] + k))) { touchedSlots.add(k); nextSlot = (k + 1) % n; return k; }
    usedSlots.delete(k);
  }
  throw new Error(`no free port pair in ${API_PORTS.join("-")} / ${UI_PORTS.join("-")}`);
}
const killTree = (pid) => { if (pid) spawnSync("taskkill", ["/PID", String(pid), "/T", "/F"], { stdio: "ignore", windowsHide: true }); };
const running = new Set();

const RUN_TMP = fs.mkdtempSync(path.join(os.tmpdir(), "v2s_shards_"));
let cleaned = false;
function cleanup() {
  if (cleaned) return;
  cleaned = true;
  for (const c of running) killTree(c.pid);
  rmrf(RUN_TMP);
}
process.on("SIGINT", () => { console.log("\ninterrupted: killing shards"); cleanup(); process.exit(130); });
process.on("exit", cleanup);

let seq = 0;
async function runShard(s, alone) {
  const dir = path.join(RUN_TMP, `${String(++seq).padStart(3, "0")}_${s.name.replace(/[^\w.-]+/g, "_")}`);
  fs.mkdirSync(dir, { recursive: true });
  const log = path.join(dir, "log.txt");
  const fd = fs.openSync(log, "w");
  let cmd, args, cwd, env, slot = null;
  if (s.kind === "pw") {
    slot = await takeSlot();
    const list = path.join(dir, "tests.txt");
    fs.writeFileSync(list, s.lines.join("\n") + "\n", "utf8");
    [cmd, args, cwd] = [process.execPath, [PW_CLI, "test", `--project=${s.project}`, `--test-list=${list}`, "--workers=1"], HERE];
    env = { ...process.env, E2E_PROJECTS: s.project, E2E_API_PORT: String(API_PORTS[0] + slot), E2E_UI_PORT: String(UI_PORTS[0] + slot),
      PROTO_DATA_DIR: path.join(dir, "sandbox"), E2E_OUTPUT_DIR: path.join(dir, "out"), E2E_JSON: path.join(dir, "report.json"),
      E2E_WORKERS: "1", WEBUI_DIST: DIST, PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1", NO_PROXY: "*", no_proxy: "*", FORCE_COLOR: "0" };
  } else {
    [cmd, args, cwd] = [s.cmd[0], s.cmd.slice(1), s.cwd];
    env = { ...process.env, PYTHONIOENCODING: "utf-8", NO_PROXY: "*", no_proxy: "*" };
  }
  const t0 = Date.now();
  const code = await new Promise((res) => {
    const c = spawn(cmd, args, { cwd, env, stdio: ["ignore", fd, fd], windowsHide: true });
    running.add(c);
    const to = setTimeout(() => { fs.writeSync(fd, `\n[run_shards] timeout ${opt.timeoutMin} min: killing\n`); killTree(c.pid); }, opt.timeoutMin * 60_000);
    c.on("error", (e) => { fs.writeSync(fd, `\n[run_shards] spawn error: ${e.message}\n`); });
    c.on("close", (code) => { clearTimeout(to); running.delete(c); res(code ?? 1); });
  });
  fs.closeSync(fd);
  const sec = (Date.now() - t0) / 1000;
  const text = fs.readFileSync(log, "utf8");
  let ok = code === 0, tests = s.tests, passed = null;
  if (s.kind === "pw") {
    const st = readJson(path.join(dir, "report.json"), null)?.stats;
    if (st) { tests = st.expected + st.unexpected + st.flaky + st.skipped; passed = st.expected + st.flaky; ok = ok && st.unexpected === 0 && tests > 0; }
    else ok = false;
    if (slot !== null) usedSlots.delete(slot);
  } else {
    let m;
    if ((m = text.match(/^Ran (\d+) tests?/m))) tests = Number(m[1]);
    else if ((m = text.match(/(\d+) passed/))) tests = Number(m[1]) + Number(text.match(/(\d+) failed/)?.[1] || 0);
  }
  return { ok, sec, tests, passed, code, dir, log, text, alone };
}

// ---------- main ----------
const T0 = Date.now();
let shards = planShards();
const curHashes = hashAll();
let changed = null;
if (opt.mode === "affected") ({ shards, changed } = affected(shards, curHashes));
if (opt.only) shards = shards.filter((s) => opt.only.test(s.name));
if (changed) console.log(`changed since the last ALL GREEN: ${changed.length}\n` + changed.map((c) => "  " + c).join("\n"));
if (!shards.length) {
  console.log(changed ? "no changes affecting the tests since the last ALL GREEN: 0 shards" : "0 shards match");
  process.exit(0);
}
const times = readJson(TIMES, {});
const est = (s) => times[s.name] ?? (s.kind === "pw" ? 6 + 4 * s.tests : 5);
shards.sort((a, b) => est(b) - est(a));                     // longest first
const hasPw = shards.some((s) => s.kind === "pw");
const ramSlots = Math.max(1, Math.floor(os.freemem() / ((hasPw ? 0.4 : 0.15) * 2 ** 30)));
const portSlots = hasPw ? (API_PORTS[1] - API_PORTS[0] + 1) : Infinity; // only playwright shards hold an API/UI port pair
const envJobs = Number(process.env.V2S_SHARDS_JOBS || 0);
const cpuDefault = Math.max(1, os.cpus().length - 1); // maximize CPU throughput while keeping 1 thread for OS/UI
const reqJobs = opt.jobs !== Infinity ? opt.jobs : (envJobs > 0 ? envJobs : cpuDefault);
const jobs = Math.max(1, Math.min(shards.length, reqJobs, ramSlots, portSlots));
console.log(`${shards.length} shards, ${shards.reduce((n, s) => n + (s.tests || 0), 0)}+ tests, ${jobs} jobs ` +
  `(cpus ${os.cpus().length}, free RAM ${(os.freemem() / 2 ** 30).toFixed(1)} GB)`);
if (opt.list) {
  for (const s of shards) console.log(`  ${s.name.padEnd(30)} ${String(s.tests ?? "?").padStart(3)}  ~${fmtT(est(s))}`);
  process.exit(0);
}

if (shards.some((s) => s.kind === "pw")) {
  if (opt.build) {
    const t = Date.now();
    process.stdout.write(`vite build -> ${DIST} ... `);
    const r = spawnSync(process.execPath, [path.join(FRONT, "node_modules", "vite", "bin", "vite.js"), "build", "--outDir", DIST, "--emptyOutDir", "--logLevel", "warn"],
      { cwd: FRONT, encoding: "utf8", windowsHide: true });
    if (r.status !== 0) { console.log("FAILED\n" + r.stdout + r.stderr); process.exit(2); }
    console.log(fmtT((Date.now() - t) / 1000));
  } else if (!fs.existsSync(path.join(DIST, "index.html"))) { console.error(`--no-build: no build in ${DIST}`); process.exit(2); }
}

const results = new Map();
let done = 0;
const report = (s, r, tag) => console.log(`[${String(++done).padStart(2)}/${shards.length}] ${tag.padEnd(4)} ${s.name.padEnd(30)} ${String(r.tests ?? "?").padStart(3)} tests  ${fmtT(r.sec)}`);
{
  const queue = [...shards];
  await Promise.all(Array.from({ length: jobs }, async () => {
    for (let s; (s = queue.shift()); ) {
      const r = await runShard(s, false);
      results.set(s, { first: r });
      report(s, r, r.ok ? "ok" : "fail");
    }
  }));
}
const failed = shards.filter((s) => !results.get(s).first.ok);
if (failed.length) {
  console.log(`\nre-running ${failed.length} failed shard(s) alone ...`);
  done = 0;
  for (const s of failed) {
    const r = await runShard(s, true);
    results.get(s).retry = r;
    console.log(`  ${r.ok ? "OK*" : "FAIL"} ${s.name} (${fmtT(r.sec)})`);
  }
}

// ---------- summary ----------
const rows = shards.map((s) => {
  const { first, retry } = results.get(s);
  const status = first.ok ? "OK" : retry?.ok ? "OK*" : "FAIL";
  const last = retry || first;
  return { s, status, tests: last.tests, passed: last.passed, sec: first.sec + (retry?.sec || 0), last, first };
}).sort((a, b) => a.s.name.localeCompare(b.s.name));
const W = Math.max(5, ...rows.map((r) => r.s.name.length));
console.log(`\n${"shard".padEnd(W)} | tests | status | time`);
console.log(`${"-".repeat(W)}-|-------|--------|-------`);
for (const r of rows) console.log(`${r.s.name.padEnd(W)} | ${String(r.tests ?? "?").padStart(5)} | ${r.status.padEnd(6)} | ${fmtT(r.sec)}`);
const total = rows.reduce((n, r) => n + (r.tests || 0), 0);
const green = rows.every((r) => r.status !== "FAIL");
for (const r of rows) if (r.status === "OK") times[r.s.name] = Math.round(r.first.sec * 10) / 10;
fs.mkdirSync(CACHE, { recursive: true });
fs.writeFileSync(TIMES, JSON.stringify(times, null, 1));

rmrf(FAIL_DIR);
for (const r of rows.filter((r) => r.status === "OK*")) // keep the failure under load for a look
  fs.cpSync(r.first.dir, path.join(FAIL_DIR, "load_" + r.s.name.replace(/[^\w.-]+/g, "_")), { recursive: true });
if (!green) {
  for (const r of rows.filter((r) => r.status === "FAIL")) {
    const dst = path.join(FAIL_DIR, r.s.name.replace(/[^\w.-]+/g, "_"));
    fs.cpSync(r.last.dir, dst, { recursive: true });
    console.log(`\n==== FAIL ${r.s.name} (log, report, traces: ${dst}) ====`);
    console.log(r.last.text.split("\n").filter((l) => !/^\s*(✓|ok )/.test(l)).slice(-60).join("\n"));
  }
}
const flaky = rows.filter((r) => r.status === "OK*").map((r) => r.s.name);
if (flaky.length) console.log(`\nOK* (failed only under load, passed alone): ${flaky.join(", ")} (logs of the load run: ${rel(FAIL_DIR)}/load_*)`);
const wall = (Date.now() - T0) / 1000;
console.log(`\n${rows.length} shards, ${total} tests, wall ${fmtT(wall)} (sum of shards ${fmtT(rows.reduce((n, r) => n + r.sec, 0))}), jobs ${jobs}`);
if (green && !opt.only) {
  fs.writeFileSync(MANIFEST, JSON.stringify({ time: new Date().toISOString(), mode: opt.mode, files: curHashes }, null, 1));
  console.log(`manifest updated: ${rel(MANIFEST)}`);
}

// the pool ports must be free again: kill whatever of ours still listens there
cleanup();
const busy = [];
for (const k of touchedSlots) for (const p of [API_PORTS[0] + k, UI_PORTS[0] + k]) if (!(await portFree(p))) busy.push(p);
if (busy.length) {
  const ns = spawnSync("netstat", ["-ano", "-p", "TCP"], { encoding: "utf8", windowsHide: true }).stdout || "";
  for (const p of busy) {
    const m = ns.split("\n").find((l) => new RegExp(`127\\.0\\.0\\.1:${p}\\s.*LISTENING`).test(l));
    const pid = m?.trim().split(/\s+/).pop();
    if (pid && pid !== "0") killTree(pid);
    console.log(`port ${p} was still busy (pid ${pid ?? "?"}): killed`);
  }
}
console.log(green ? "ALL GREEN" : "FAILED");
process.exit(green ? 0 : 1);
