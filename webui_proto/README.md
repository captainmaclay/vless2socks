# Chains web UI prototype

A web version of the vless2socks "Цепочки" (Chains) tab. A FastAPI backend wraps the current chains business logic (`chains_model`, `chains_failover`, `apps_model`). A React SPA renders the UI, and a pywebview window hosts it like a desktop app.

## Stack

| Layer | Tech |
|---|---|
| Backend | Python 3, FastAPI, uvicorn, sse-starlette (SSE), pywebview (native window). venv in `.venv` |
| Frontend | Vite, React 19, TypeScript, Tailwind 4, Radix/shadcn UI, @xyflow/react (chain graph), TanStack Query, zustand |
| Contract | `API.md` (hand-written). OpenAPI-generated TS types in `frontend/src/gen/api-types.ts` |
| Tests | pytest (`backend/test_api.py`), Playwright (`e2e/`, system Chrome, headless) |

## Layout

```
webui_proto/
  API.md               API contract + Tk widget -> API coverage
  run_proto.bat        launcher (window or --server-only)
  backend/
    server.py          FastAPI app: /api/*, SSE /api/events, serves frontend/dist
    app_window.py      uvicorn in a thread + pywebview window; --server-only
    test_api.py        pytest smoke tests on a temp sandbox
    data/              sandbox_settings.json, sandbox_nodes.json (runtime, sandbox only)
  frontend/
    src/               React app (src/mock.ts = in-browser mock backend, src/gen/ = generated types)
    dist/              production build (served by the backend and by `vite preview`)
    TESTIDS.md         data-testid list used by e2e
  e2e/                 Playwright suites; own package.json / node_modules (pinned)
  tools/
    gen_types.bat/.py  OpenAPI -> TypeScript codegen (+ --check)
```

## Running

All commands are run from `webui_proto\`.

| What | Command | URL |
|---|---|---|
| Window (pywebview) | `run_proto.bat` | window over http://127.0.0.1:8765 |
| Server only | `run_proto.bat --server-only` | http://127.0.0.1:8765/ |
| Keep sandbox between runs | add `--keep-sandbox` | |
| Mode / port | `.venv\Scripts\python backend\app_window.py --mode sandbox --server-only --port 8770` | http://127.0.0.1:8770/ |
| Frontend dev (HMR, proxies /api to :8765) | `cd frontend && npm run dev` | http://127.0.0.1:5173/ |
| Mock (no backend) | open any frontend URL with `?mock=1` | e.g. http://127.0.0.1:5173/?mock=1 |
| Build frontend | `cd frontend && npm run build` (output in `frontend\dist`) | |

If `/api/state` fails, the frontend falls back to mock automatically and shows a "демо-данные" badge.

### Modes

`app_window.py [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox]`. The default is `--mode live --port 8765`. If our server already holds the port, the window attaches to it; if something else holds it, a free port is picked.

- **sandbox** (demo / tests): on start, the live `settings.json` is copied (read only) to `backend/data/sandbox_settings.json`. Nodes come from `instances.json` with no links or keys. Every write goes to the sandbox, and a stub `settings_manager` points any default settings access at the sandbox. Runtime actions (start, stop, check, pings, exit IP, Chrome) are mocked, and their fields carry `"mock": true`. `PROTO_DATA_DIR=<dir>` moves the sandbox to another folder; tests and codegen use temp dirs. `POST /api/sandbox/reset` copies the live settings in again, resets `main_reserve_shared_vless` to `true` and `chains_speed_preset` to `"max"`, and clears mock runtime state.
- **live** (the default): works on the real `settings.json` chains and apps and the chains mod runtime, and sends REFRESH to the mod and host after each write. Never point tests at live mode: the e2e API suite refuses to run unless `meta.sandbox` is true.

## Tests

> Agents (user decision 15.11.2026 / 17.11.2026): the only test command is the sharded runner `node e2e/run_shards.mjs` (`--affected` after a change, `--full` once to ALL GREEN before a report / commit; `npx tsc --noEmit` in `frontend` for frontend changes), see `../TESTING.md` and `docs/main/WORKFLOW.md`. The commands below are its building blocks for manual debugging. The old Tk unittest suite (`tools/test_shards.py`, `run_tests.py`) is obsolete and is not run.

| Suite | Command | Notes |
|---|---|---|
| Backend API (pytest) | `.venv\Scripts\python -m pytest backend\test_api.py -q` | temp sandbox via `PROTO_DATA_DIR` |
| e2e, all | `cd e2e && node run.mjs` | starts and stops its own servers |
| e2e, mock UI only | `node run.mjs --project ui` | `vite preview` of `frontend\dist` on :5181 (strict), `?mock=1` |
| e2e, API smoke + live UI | `node run.mjs --project api` | backend `--mode sandbox --server-only --port 8770`, data in `e2e\.data\` |
| Sharding / filter | `node run.mjs --shard 1/3`, `node run.mjs --grep rename` | fullyParallel, workers = min(cores-1, 6) |
| Codegen | `tools\gen_types.bat` | regenerates `frontend\src\gen\api-types.ts` (+ `openapi.json`) |
| Codegen stale check (CI) | `tools\gen_types.bat --check` | exit 1 if the generated files differ from the current backend |

e2e setup (one time): `cd e2e && set PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 && npm ci`. The tests use the installed Google Chrome (`channel: "chrome"`), always headless. No Playwright browsers are downloaded. The e2e suite never builds the frontend; it tests whatever is in `frontend\dist`. Reports go to `e2e\test-results\` (`results.json`, plus traces of failed tests).

codegen: `tools\gen_types.py` imports `backend/server.py` in-process (no server, a temp `PROTO_DATA_DIR`, so there are no writes) and dumps `app.openapi()`. It then runs `openapi-typescript` (pinned, from `e2e\node_modules`).

## Ports

| Port | Used by |
|---|---|
| 8765 | backend default (window / `--server-only`), dev proxy target |
| 5173 | `vite` dev server |
| 5181 | e2e: `vite preview` of dist (strict) |
| 8770 | e2e: backend in sandbox mode |
