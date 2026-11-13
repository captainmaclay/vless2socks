# Chains web UI: API

Server: `127.0.0.1:8765` (or `--port N`). API is under `/api`. The frontend is served from the dist folder (dev:
`frontend/dist`; frozen: `<exe dir>\webui\dist` or `sys._MEIPASS\webui\dist`) with a fallback to index.html for SPA routes.

`run_proto.bat [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox]` = `backendpp_window.py` with the same
arguments. **Default mode: live.** Single instance: when the port is held by our server the window opens against it
(`--server-only`: exit 0); when something else holds it a free port is picked. Frozen app: `import app_window; app_window.run(mode="live", port=8765, server_only=False)`.

**Live mode** (see "Live mode" below): the real `settings.json` and the real runtime of the chains mod.

**Sandbox mode** (`--mode sandbox`, demo / tests). On every start the server copies `settings.json` to
`backend/data/sandbox_settings.json` and derives `backend/data/sandbox_nodes.json` from `instances.json` (sid, name,
proto, port, host, flag, bridge only). A stub `settings_manager` module redirects any default settings access to the
sandbox (sandbox only). Runtime is mocked (`"mock": true`): auto chains are `up`, new chains / clones `down`, start →
`starting` → `up` after 2 s, a port is allocated on start.

Errors use the shape `{detail}`: 404 unknown chain / hop / set, 409 refusal of the model (Russian reason, as in the Tk
status line) or of the mod (`ERR ...`), 422 bad input, 503 the chains mod (or vless2socks host) does not answer, 403 a
path that is not a program path of the chains' apps.

## Contract endpoints

| Method | Path | Body | Model call |
|---|---|---|---|
| GET | /api/state | | `{chains, nodes, sets, failover_sets, meta}` (meta: see "Live mode") |
| POST | /api/chains | `{name?, hops?:[{kind,ref}]}` | new_chain (each hop checked with hop_problem) → Chain |
| DELETE | /api/chains/{cid} | | remove_chain (409 for a service On-Bridge chain) → `{ok}` |
| POST | /api/chains/{cid}/rename | `{name}` | rename → Chain |
| POST | /api/chains/{cid}/clone | | clone_chain → new Chain |
| POST | /api/chains/{cid}/hops | `{index, kind, ref}` | can_add + hop_problem + insert_hop → Chain |
| PUT | /api/chains/{cid}/hops/{i} | `{kind, ref}` | replace_hop; for hop 1 of a service chain, set_onbridge_pool(pref) → Chain |
| DELETE | /api/chains/{cid}/hops/{i} | | remove_hop (409 for the last hop) → Chain |
| PATCH | /api/chains/{cid}/hops/{i} | `{socket?,fast?,reserve?,lock?,type?,ref?}` | set_hop_socket/fast/reserve/lock/type; 409 with the reason from type_problem / lock_reason / reserve_problem / the ValueError → Chain |
| POST | /api/chains/{cid}/start, /stop | | live: mod START / STOP → Chain; sandbox: mock → Chain |
| POST | /api/chains/{cid}/check | | live: CHECK cid -1 in background → `{ok, started, chain}`; sandbox: mock → Chain |
| GET | /api/events | | SSE, see "Live mode" (events `mod`, `status` (diffs only), `changed`, `check`, `chrome`) |

`ref` in PATCH is optional: it names the proxy of the new type, for when the current one is a different type.

The Chain contract fields are all present. Extra Chain fields: `service`, `service_node`, `clone_of`, `named`, `apps:[{sys,label}]`, `standard`, `units:[{id,main,ref,bridge}]`, `can_add_left`, `can_add_right` (null, or the reason it is not allowed), `mock`, plus the runtime extras of "Live mode" (`running`, `ping_ms`, `exit_flag`, `exit_country_name`, `checked_at`, `error`, `retry_in`, `via`, `checking`, `users`; units get `active, ok, ms, error, running, kill, via`).
Extra Hop fields: `flag`, `role` ("bridge1".."выход"), `pool`, `sets`, `lock_reason`, `node_hop`, and runtime `running, note, error, nested, cands, fav, fav_n, reserve_n, reserve_ok, checking`. `country` is the ISO code derived from the flag.
Extra node fields: `flag`, `port`, `bridge`, `running`.
Extra set fields: `types`, `builtin`, `proxies`, `users`.

## Added endpoints

| Method | Path | Body | Purpose / model call |
|---|---|---|---|
| PATCH | /api/chains/{cid} | `{enabled}` | the "авто" checkbox (chain.auto) |
| POST | /api/check_all | | "⟳ Проверить все": live → `{ok, started:[cid]}` (running chains, background CHECK); sandbox → `{ok, chains}` |
| POST | /api/chains/{cid}/chrome | | "◎ Chrome": live → START if needed + chrome_launch in background → `{ok, started}`, then SSE `chrome {cid, ok, error?}`; sandbox: mock |
| POST | /api/chains/{cid}/hops/{i}/move | `{delta:-1\|1}` | "← Влево / Вправо →" (move_hop + hop_problem) |
| POST | /api/chains/{cid}/hops/{i}/auto | `{on, pool?}` | "🔄 Автоподбор…" (set_hop_auto) |
| POST | /api/chains/{cid}/hops/{i}/sets | `{set_ids}` | "⭐ Наборы избранного…" (bind_sets); `[]` = "● Один прокси" (bind_set "") |
| GET | /api/chains/{cid}/hops/{i}/menu | | hop menu state: the reason for each disabled item (types, lock, socket, fast, reserve, auto, left, right, remove), `sets_for`, `wg_conflicts`, `hop_id` |
| GET | /api/chains/{cid}/candidates?index=&mode=insert\|replace&type= | | picker list: nodes with `problem` (null = allowed). Use cid=`new` for a new chain |
| POST | /api/chains/{cid}/hops/{i}/globe | `{wait?}` | 🌐 check of hop i (i = -1: whole chain): live CHECK cid i (see "Live mode"); sandbox: mock `{ok, ip, country, flag, ms, mock}` |
| POST | /api/chains/{cid}/subs | | "＋ Сабцепочка" (chains_failover.add_sub) |
| DELETE | /api/chains/{cid}/subs/{uid} | | "✕" on a unit row (remove_sub) |
| POST | /api/chains/{cid}/standard | `{on}` | "Стандартная отказоустойчивость" (apply_standard / clear_standard) |
| GET | /api/select/system_profile | | "Выделить SystemProfile" → `{ids}` |
| POST | /api/select/standard | `{ids}` | "Включить Стандарт. отказоустойчивость" for the selected chains → `{ok,skip,fail}` |
| GET / POST | /api/sets | `{name, types, proxies}` | "★ Избранное": list / new_set |
| PUT / DELETE | /api/sets/{id} | `{name?, proxies?, types?}` | update_set (+sync_sets) / remove_set |
| GET / PUT | /api/settings/failover | `{sets}` | ⚙ "Bridge отказоустойчивости" sets (set_failover_sets) |
| POST | /api/chains/{cid}/bridge/source | `{source:"group"\|"sets", set_ids?}` | service chain: bridge source |
| POST | /api/chains/{cid}/bridge/sets | `{set_ids}` | "＋ Добавить наборы…" |
| DELETE | /api/chains/{cid}/bridge/sets/{set_id} | | "－ Убрать набор" |
| POST | /api/chains/{cid}/bridge/exclude | `{sid, on}` | "🚫 Исключить мост" / "↩ Вернуть мост" |
| POST | /api/chains/{cid}/bridge/drop | | "🗑 Удалить текущий мост" → Chain + `dropped:{old,new}` |
| GET / POST | /api/chains/{cid}/apps | `{exe}` | "+ App.exe" page: list (with paths, `?paths=false` skips the lookup) / attach_chain |
| DELETE | /api/chains/{cid}/apps/{sys} | | detach_chain |
| POST | /api/sandbox/reset | | sandbox only (409 in live): copy the live settings into the sandbox again |


## Live mode

`app_window.py [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox]`, default **live**, port 8765.

**Live** = real `settings.json` via `chains_model.load()` / `save_merged(base, mine, prefer="theirs")` (+ `apps_model`), real
runtime through the chains mod control port `127.0.0.1:10196` (VIEWS / STATE / START / STOP / CHECK), real node list from the
host IPC `NODE_LIST` (fallback: instances.json). After every write: `chains_model.notify("webui")` = REFRESH to host + mod
chains + mod apps. **Sandbox** = the old behaviour (copy + mocks), for demo / tests.

### meta (GET /api/state → `meta`)
`{mode:"live"|"sandbox", mod_up:bool, mod_version:str|null, host_up:bool, sandbox:bool, mock_runtime:bool, max_hops, hop_types, max_subs}`.
When `mod_up` is false: show the banner "служба Цепочек не запущена"; runtime fields are `null` / `"unknown"`; editing works.

### Runtime fields of Chain (live: from mod VIEWS + STATE; sandbox: mock)
| Chain field | type | source |
|---|---|---|
| state | "up"\|"down"\|"starting"\|"error"\|"unknown" | running && ok → up; running && ok false/error → error; running && ok null → starting; !running → down; mod down → unknown |
| running | bool\|null | STATE.running |
| ping_ms | int\|null | VIEW.ping_ms (whole chain) |
| exit_ip, exit_country, exit_flag | str\|null | VIEW.ip, STATE.country, VIEW.flag |
| checked_at | "HH:MM"\|null | VIEW.at |
| error | str\|null | VIEW.error |
| retry_in | int\|null | STATE.retry_in (s to the next restart after an error) |
| via | int\|null | STATE.via (local port hop 1 goes through) |
| local_socks / local_http | int\|null | chain.port (VIEW.port) / http_port(port) |
| users | [str] | VIEW.users ("Приложение1 › Ktalk") |
| units[] | | `{id, main, ref, bridge, active, ok, ms, error, running, kill, via}` (STATE.units; runtime fields null when unknown) |

Hop runtime fields: `status` "ok"\|"dead"\|"unknown" (VIEW hop.ok; "unknown" also while the mod's hop ref differs from
the stored one, i.e. before it saw an edit), `ping_ms` (Watcher measurement of the current proxy in STATE.cands[i],
usually null: the Watcher measures the pool alternatives, the chain's own ping is Chain.ping_ms), `running` (node of the hop
is up, NODE_LIST), `note` ("через :1141 · ⭐ Набор VLESS · 28"), `error` (hop_problem / WG conflict text), `nested`
`[cid,name,"A → B"]|null`, `cands:[{sid,name,ok,ms}]`, `fav`, `fav_n`, `reserve_n`, `reserve_ok`, `checking` (bool, a CHECK is running).

### Chain.bridge (service On-Bridge chains; null otherwise)
As the Tk bridge menu (ChainsConsole._bridge_menu) reads hop 1:
`{source:"group"|"sets", sets:[{id,name,size}], sources:[{sid,name,excluded,in_pool,exclude_problem}], excluded:[sid],
pool:[sid] (effective pool), current:{sid,name}|null, drop_problem:str|null, remove_set_problem:str|null}`.
`exclude_problem` / `drop_problem` - why "🚫 Исключить" / "🗑 Удалить текущий мост" is off (the last bridge of the pool).
PUT …/hops/0 of a service chain refuses (409) a bridge that is not from the source, as Tk.

### SSE /api/events
- `mod` `{up, version}` — at connect and on every change.
- `status` `{cid, ...runtime fields of Chain, hops:[{index,status,ping_ms,note,error,checking}], units:[...]}` — at connect for every
  chain, then only for chains whose runtime changed (polls VIEWS+STATE ~1 s).
- `changed` `{reason:"settings"|"chains"}` — the chain list / config changed outside (Tk window, app, another tab): refetch /api/state.
- `check` `{cid, index, state:"running"|"ok"|"fail", error?}` — globe / check progress (index -1 = whole chain).
- `chrome` `{cid, ok, error?}` — result of "◎ Chrome".
- sandbox: the same events; `status` carries `mock:true`.

**How live writes merge.** Every request loads `chains` fresh (`chains_model.load()`), keeps a deep copy as `base`,
applies the change to the loaded copy, runs `chains_model.refresh` (auto names, node mode) and stores with
`chains_model.save_merged(base, mine, prefer="theirs")`: a 3-way merge over what is stored at that moment, so edits of
the Tk window / the app / the Watcher made meanwhile are kept (on a real conflict theirs wins). `apps` edits load
`apps` fresh and store with `apps_model.save` (as ChainsConsole._edit_apps). After every write, in a thread: REFRESH to
the chains mod over its control port, then `chains_model.notify("webui")` for the host IPC and the mod apps.
The runtime record of a chain the mod has not seen yet (just created) is `state:"down"` until the next poll.

### New / changed endpoints
| Method | Path | Body | Live behaviour |
|---|---|---|---|
| GET | /api/mod | | `{up, version, host_up}` |
| POST | /api/chains/{cid}/start, /stop | | mod START / STOP → Chain (409 with ERR text) ; 503 when the mod is down |
| POST | /api/chains/{cid}/check | | CHECK cid -1 started in background → `{ok, started, chain}`; result via SSE `check` |
| POST | /api/chains/{cid}/hops/{i}/globe | `{wait?:bool}` | CHECK cid i (wait=true: blocks ≤45 s → `{ok, chain}`; default background → `{started:true}` + SSE `check`) |
| GET | /api/chains/{cid}/subs | | units list `[{id, main, ref, bridge, active, ok, ms, error, running}]` |
| PUT | /api/chains/{cid}/subs/{uid}/hop | `{kind, ref}` | hop 1 of unit `uid` from its mini strip (Tk unit_hop_click → _in_unit): main unit = PUT hop 0 of the chain; other unit = the same replace on `chains_failover.unit_chain` copy, then `set_unit_hop` → Chain. 404 unknown unit, 422 bad hop, 409 refusal (lock, hop_problem, bridge not from the source, set_unit_hop ValueError) |
| GET | /api/chains/{cid}/hops/{i}/reserve_preview | | `{problem:str\|null, nodes_to_stop:[{sid,name,port}]}` — ask before PATCH {reserve:true} |
| GET | /api/chains/{cid}/hops/{i}/menu | | + `wg_conflict_items:[{index,sid,port,running,apps,text}]` |
| POST | /api/nodes/stop | `{port}` | "Остановить узел :port (тот же ключ WireGuard)": host NODE_STOP → `{ok, error?}` (sandbox: mock) |
| GET | /api/dedupe_awg | | preview: `{plan:[{keep, keep_name, drop:[sid], drop_names}], text}` (no key hashes) |
| POST | /api/dedupe_awg | | refs → keepers in chains + apps (merged save), then host NODE_DELETE → `{ok, refs, app_refs, deleted, refused, text}` |
| GET | /api/chains/{cid}/apps | | `[{sys, label, name, exe, instance, path, found, source, others}]` (path: app_paths.resolve like the Tk page; sandbox: stored path only) |
| POST | /api/open_path | `{path}` | live only: `explorer /select,<path>` → `{ok}` (403 unless the path is a program path from GET …/apps or settings "apps"); sandbox → `{ok:false, mock:true}` |
| POST | /api/chains/{cid}/focus | | mod FOCUS cid (lights the card in the Tk window) |

## Coverage (Tk widget → API)

| Tk widget (file) | API |
|---|---|
| Head "⟳ Проверить все" (console) | POST /api/check_all (live: CHECK of running chains) |
| Head "+ Новая цепочка", then KindChooser (one proxy / sets) | POST /api/chains, then …/hops/0/sets for sets |
| Head "★ Избранное": sets manager (new, edit, delete) (picker) | /api/sets CRUD |
| Head ⚙ → ChainsSettings: choose / save failover sets | /api/settings/failover |
| ⚙ "Удалить копии AmneziaWG" (dedupe_awg) | GET /api/dedupe_awg (preview for the question) + POST /api/dedupe_awg (key_copies → replace refs → host NODE_DELETE) |
| Head "Выбор" checkbox, per-card selection | client-side only |
| Head "Выделить SystemProfile" | GET /api/select/system_profile |
| Head "Включить Стандарт. отказоустойчивость" | POST /api/select/standard |
| Card name: double click / ✎ rename (chain_strip) | POST …/rename |
| Card owner label "для: X.exe" | Chain.apps |
| Card port label | Chain.local_socks / local_http |
| ▶ Старт / ■ Стоп | POST …/start, …/stop (mod START / STOP) |
| ◎ Chrome | POST …/chrome (START + chrome_launch.launch_chain) |
| "авто" checkbox | PATCH /api/chains/{cid} {enabled} |
| ⟳ (check chain) | POST …/check (CHECK cid -1) |
| ⧉ Копия | POST …/clone |
| "+ App.exe · N" page: list, "Выбрать .exe…", "Ввести имя программы…", detach | /api/chains/{cid}/apps GET/POST/DELETE (file dialog = typed exe name) |
| App page: paths, reveal path | GET …/apps (path, found, source) + POST /api/open_path. "Обновить" (mod update_now) not covered (Tk-mod restart) |
| 🗑 delete chain | DELETE /api/chains/{cid} |
| "＋ Сабцепочка" | POST …/subs |
| Unit rows ✕ remove (subs_ui) | DELETE …/subs/{uid} |
| Unit rows role / bridge | Chain.units (main, ref, bridge); GET …/subs |
| Unit rows status / ping / active | Chain.units[].active/ok/ms/error/running (STATE.units) |
| Unit mini strips: click on hop 1 of a sub-chain | candidates + PUT …/subs/{uid}/hop (hops 2..N: the shared hop, PUT …/hops/{i}) |
| "Стандартная отказоустойчивость" checkbox | POST …/standard |
| Strip (+) left / right | POST …/hops (index 0 / len); Chain.can_add_left/right |
| Hop click (single-proxy picker / auto editor) | GET …/candidates + PUT hop / POST …/auto |
| Hop 🌐 globe | POST …/hops/{i}/globe (CHECK cid i; progress SSE `check`; Hop.checking) |
| Hop 🔒 click | PATCH hop {lock} |
| Hop ✕ remove | DELETE hop |
| Nested-chain link on a hop (focus that chain) | Hop.nested `[cid, name, "A → B"]` (focus is client-side; POST …/focus lights it in the Tk window) |
| Hop menu: "Служебный id звена" / copy id | Hop.id (copy is client-side). The id is not assigned on demand (ensure_hop_id not exposed) |
| Hop menu: sets caption / "★ Управление избранным…" | Hop.sets + /api/sets |
| Hop menu: "Заменить…" | candidates (mode=replace) + PUT |
| Hop menu: "← Влево" / "Вправо →" | POST …/move |
| Hop menu: 🔌 socket / ⚡ fast / 🛡 reserve | PATCH hop; reasons in GET …/menu |
| Hop menu: 🛡 reserve confirm "nodes to stop" | GET …/hops/{i}/reserve_preview → ask when nodes_to_stop is not empty → PATCH {reserve:true} |
| Hop menu: "Тип звена" cascade | PATCH hop {type, ref?}; reasons in menu.types |
| Hop menu: 🔒 Закрепить / 🔓 Открепить | PATCH hop {lock} |
| Hop menu: 🔄 Автоподбор… | POST …/auto |
| Hop menu: "● Один прокси" / "⭐ Наборы избранного…" | POST …/sets |
| Hop menu: "Остановить узел :port (тот же ключ WireGuard)" | menu.wg_conflict_items (running → item enabled) + POST /api/nodes/stop {port} |
| Hop menu: "Удалить звено" | DELETE hop |
| Service chain bridge menu: 🌉 group / ⭐ sets source | Chain.bridge (state) + POST …/bridge/source |
| Bridge menu: ＋ add sets / － remove set | POST / DELETE …/bridge/sets |
| Bridge menu: 🚫 exclude / ↩ include | POST …/bridge/exclude |
| Bridge menu: 🗑 drop current bridge | POST …/bridge/drop |
| Status line | 409/422 `detail` text |
| Tray, "main window", hide / quit, geometry | not covered (desktop shell) |
| Geo-block warning (sp_chain_geo_block) | enforced by hop_problem via the sandbox; no toggle |
| Mod not running | meta.mod_up false + SSE `mod {up:false}` → banner "служба Цепочек не запущена"; runtime null / "unknown"; start/stop/check → 503; edits work |
| Header mode badge | meta.mode "live" / "sandbox" |
