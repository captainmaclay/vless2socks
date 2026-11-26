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
| GET | /api/state | | `{chains, nodes, sets, failover_sets, meta, system_tun, parallel_nodes, reserve_pool, reserve_chain, reserve_chain2, reserve2, donor_nodes, main_reserve_shared_vless, tun_allow_tethering_adapters}` (meta: see "Live mode"; the main node chain first, the reserve node chain second - see "Reserve node chain") |
| POST | /api/chains | `{name?, hops?:[{kind,ref}]}` | new_chain (each hop checked with hop_problem) → Chain |
| DELETE | /api/chains/{cid} | | remove_chain (409 for a service On-Bridge chain, the main node and the reserve node chain) → `{ok}` |
| POST | /api/chains/{cid}/rename | `{name}` | rename → Chain |
| POST | /api/chains/{cid}/clone | | clone_chain → new Chain |
| POST | /api/chains/{cid}/hops | `{index, kind, ref}` | can_add + hop_problem + insert_hop → Chain; on a service On-Bridge chain allows inserting intermediate hops at `1 <= index <= len(hops) - 1` (between hop 0 and the exit node; `node_hop` shifts to `len - 1`); `index == 0` or `index >= len(hops)` → 409 `SERVICE_LOCKED` |
| PUT | /api/chains/{cid}/hops/{i} | `{kind, ref}` | replace_hop; on a service chain: hop 0 (`@main`/`@reserve`/`@reserve2` → `set_onbridge_carrier`, proxy on bridgeless → `restore_onbridge_bridge`, else `set_onbridge_pool`), intermediate hops `1 <= i < len - 1` replace normally, exit hop `len - 1` → 409 `SERVICE_LOCKED` → Chain |
| DELETE | /api/chains/{cid}/hops/{i} | | remove_hop (409 for the last hop); on a service On-Bridge chain: hop 0 calls `remove_onbridge_bridge` (bridgeless over `@main` / `@reserve` / `@reserve2`, 409 if no carrier is available), intermediate hops `1 <= i < len - 1` remove normally (shifting `node_hop` to `len - 1`), exit hop `len - 1` stays 409 `SERVICE_LOCKED` → Chain |
| PATCH | /api/chains/{cid}/hops/{i} | `{socket?,fast?,reserve?,lock?,type?,ref?}` | set_hop_socket/fast/reserve/lock/type (allowed on intermediate hops `1 <= i < len - 1` of service On-Bridge chains; exit hop stays `SERVICE_LOCKED`); 409 with the reason from type_problem / lock_reason / reserve_problem / the ValueError → Chain |
| POST | /api/chains/{cid}/start, /stop | | live: mod START / STOP → Chain; sandbox: mock → Chain |
| POST | /api/chains/{cid}/check | | live: CHECK cid -1 in background → `{ok, started, chain}`; sandbox: mock → Chain |
| GET | /api/events | | SSE, see "Live mode" (events `mod`, `status` (diffs only), `changed`, `check`, `chrome`) |

`ref` in PATCH is optional: it names the proxy of the new type, for when the current one is a different type.

The Chain contract fields are all present. Extra Chain fields: `service`, `service_node`, `bridgeless` (`bool`, service On-Bridge chain whose sole bridge was removed to ride `@main` / `@reserve` / `@reserve2`), `main_slot` (`1 | 2 | null`, Main Node slot), `clone_of`, `named`, `apps:[{sys,label}]`, `standard`, `units:[{id,main,ref,bridge}]`, `can_add_left`, `can_add_right` (null, or the reason it is not allowed), `through_main`, `through_main_blockers`, `parallel_main`, `parallel_main_source`, `parallel_paths`, `telegram_proxy` (`bool`, whether the chain is marked for TelegramProxy), `mock`, plus the runtime extras of "Live mode" (`running`, `ping_ms`, `exit_flag`, `exit_country_name`, `checked_at`, `error`, `retry_in`, `via`, `checking`, `users`; units get `active, ok, ms, error, running, kill, via`).
Extra Hop fields: `carrier` (`"@main"|"@reserve"|"@reserve2"|null`, set on a bridgeless carrier hop 0), `flag`, `role` ("bridge1".."выход"), `pool`, `sets`, `lock_reason`, `node_hop`, and runtime `running, note, error, nested, cands, fav, fav_n, reserve_n, reserve_ok, checking`. `country` is the ISO code derived from the flag.
Extra node fields: `flag`, `port`, `bridge`, `running`.
Extra set fields: `types`, `builtin`, `proxies`, `users`.

## Added endpoints

| Method | Path | Body | Purpose / model call |
|---|---|---|---|
| PATCH | /api/chains/{cid} | `{enabled?, through_main?, parallel_main?, tun_bypass?, dup_vps?, allow_ru_by?, telegram_proxy?}` | chain switches: "авто" (`auto`), "Through Главный TUN" (automated enablement → Chain + `automation:{actions,warnings}`), "Параллельный Главный узел" (automated enablement → Chain + `automation:{actions,warnings}`), "Напрямую, мимо TUN", "Дублирование через VPS", `allow_ru_by`, `telegram_proxy` (`bool`, 422 on non-bool; marks chain for TelegramProxy dispatcher & Overview `sys:telegram`) |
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
| GET / PUT | /api/settings/system_tun | `{enabled?, port?, tun_name?, main2_enabled?, port2?, tun_slot?, chains_slot?}` | ⚙ "Главный узел — TUN на всю систему" + Dual Main Node ("Главный узел 2", independent `tun_slot`/`chains_slot`) → SYSTUN (see "Main node") |
| GET / PUT | /api/settings/tun_allow_tethering_adapters | `{enabled: bool}` | ⚙ System TUN: allow USB/Wi-Fi tethering adapters (settings `tun_allow_tethering_adapters`, default `false`, 422 non-bool; live: triggers host IPC `settings.system_tun_retry` `{force_tick: true}` when enabled while TUN is stopped; reflected in `state.tun_allow_tethering_adapters` and SSE `changed`) |
| POST | /api/settings/system_tun/direct/refresh | | "Обновить прямые": start the direct probe → `{direct_set (probing: true), direct_candidates}` |
| POST | /api/settings/system_tun/direct | `{sid}` | add a VLESS proxy to the direct set by hand → `{direct_set, direct_candidates}`; 400 |
| DELETE | /api/settings/system_tun/direct/{sid} | | take the proxy out of the direct set → `{direct_set, direct_candidates}`; 404 |
| POST | /api/chains/{cid}/bridge/source | `{source:"group"\|"sets", set_ids?}` | service chain: bridge source |
| POST | /api/chains/{cid}/bridge/sets | `{set_ids}` | "＋ Добавить наборы…" |
| DELETE | /api/chains/{cid}/bridge/sets/{set_id} | | "－ Убрать набор" |
| POST | /api/chains/{cid}/bridge/exclude | `{sid, on}` | "🚫 Исключить мост" / "↩ Вернуть мост" |
| POST | /api/chains/{cid}/bridge/drop | | "🗑 Удалить текущий мост" → Chain + `dropped:{old,new}` |
| POST | /api/chains/{cid}/bridge/restore | `{ref?}` | restore a proxy bridge on a bridgeless service On-Bridge chain (`restore_onbridge_bridge`; 409 if not a service chain or no bridge available) → Chain |
| GET / POST | /api/chains/{cid}/apps | `{exe}` | "+ App.exe" page: list (with paths, `?paths=false` skips the lookup) / attach_chain |
| DELETE | /api/chains/{cid}/apps/{sys} | | detach_chain |
| POST | /api/sandbox/reset | | sandbox only (409 in live): copy the live settings into the sandbox again; resets `main_reserve_shared_vless` to `true`, `tun_allow_tethering_adapters` to `false`, `chains_speed_preset` to `"max"`, and clears mock runtime state |


## Live mode

`app_window.py [--mode live|sandbox] [--server-only] [--port N] [--keep-sandbox]`, default **live**, port 8765.

**Live** = real `settings.json` via `chains_model.load()` / `save_merged(base, mine, prefer="theirs")` (+ `apps_model`), real
runtime through the chains mod control port `127.0.0.1:10196` (VIEWS / STATE / START / STOP / CHECK), real node list from the
host IPC `NODE_LIST` (fallback: instances.json). After every write: `chains_model.notify("webui")` = REFRESH to host + mod
chains + mod apps. **Sandbox** = the old behaviour (copy + mocks), for demo / tests.

### meta (GET /api/state → `meta`)
`{mode:"live"|"sandbox", mod_up:bool, mod_version:str|null, host_up:bool, sandbox:bool, mock_runtime:bool, max_hops, hop_types, max_subs}` (max_subs - the subs "Стандартная отказоустойчивость" adds, STANDARD_UNITS - 1; "＋ Сабцепочка" has no limit).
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
| units[] | | `{id, main, ref, bridge, active, ok, ms, error, running, kill, via, parallel, parallel_problem}` (STATE.units; runtime fields null when unknown). `parallel` / `parallel_problem` (18.11.2026, third round) - the unit's OWN reserve nodes of hop 1 ("Резервный узел", same row shape as Hop.parallel; the main unit = hop 1 of the chain, a sub = its own "hop"; member health - STATE `par` of hop 1 = the active unit's probe) / why its "＋ резерв" is off |
| par_route | `{id, name, parallel, bridge}`\|null | a socket-exit chain (its exit is the socket of a node that is the node hop of another chain, `chains_model.exit_route`, e.g. chain-29 → On-Bridge chain-19): that chain. `bridge` (18.11.2026) - its CURRENT bridge `{sid, label, type, country, flag, status, ping_ms, unit_id, units, parallel: [labels]}` (the active unit's, else hop 1; null - no proxy hop 1): the real first link of this chain's traffic - the scheme shows it instead of the chain's own hop 1, which carries none of it ("мост цепочки узла", link to that chain) |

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
On a **bridgeless** service On-Bridge chain (`Chain.bridgeless: true`, after `DELETE /api/chains/{cid}/hops/0` or `PUT …/hops/0` with a carrier ref `@main`/`@reserve`/`@reserve2`): `Chain.bridge` returns `{bridgeless: true, carrier, source: "group", sets: [], sources: [], excluded: [], pool: [], current: {sid, name}, saved_bridge: {ref, name}|null, drop_problem, remove_set_problem}`; `hops[0]` carries `carrier`, `port` (Main TUN or Reserve chain port), `type` (`"tun"` / `"chain"`), and `status`/`ping_ms` from the carrier chain; when `hops[0].ref == "@main"`, `via_main` and `parallel_paths` are `null` (no duplicate Main Node). `PATCH /api/chains/{cid}` `{through_main: true}` on a bridgeless chain switches carrier to `"@main"` (preserving a previous `@reserve`/`@reserve2` in `hops[0].parallel`) and runs Main TUN automation. `POST /api/chains/{cid}/bridge/restore` (`{ref?}`) or `PUT …/hops/0` with a proxy `ref` restores the proxy bridge.

### Main node (System TUN & Dual Main Node, build/system_tun_brief.md, 16.11.2026 / 25.11.2026)
settings.json `"system_tun": {"enabled": false, "port": 1888, "tun_name": "v2s-system", "main2_enabled": false, "port2": 1889, "tun_slot": 1, "chains_slot": 1}`; Main Node 1 = the chain `"service": "system_tun"` (slot 1), Main Node 2 = the chain `"service": "system_tun_2"` (slot 2, hidden in `GET /api/state` while `main2_enabled` is false).
- SYSTUN (`GET /api/settings/system_tun`, `/api/state` `system_tun`) = `{enabled, port, tun_name, main2_enabled, port2, tun_slot, chains_slot, chain: cid|null, current: {sid,name}|null (slot 1 hop 1), state, chain2: cid|null, current2: {sid,name}|null (slot 2 hop 1), state2, tun_chain: cid|null (active tun_slot chain), chains_chain: cid|null (active chains_slot chain), admin: true, direct, direct_set, direct_candidates, port_min, port_max}`.
- `PUT /api/settings/system_tun` `{enabled?, port?, tun_name?, main2_enabled?, port2?, tun_slot?, chains_slot?}` (at least one):
  - 422 on bad types (`enabled`/`main2_enabled` must be bool; `port`/`port2` int 1024–55535; `tun_slot`/`chains_slot` int 1 or 2; `tun_name` valid adapter string 1–32 chars).
  - 409 `{detail}`: `tun_slot == 2` or `chains_slot == 2` while resulting `main2_enabled` is false (`"Сначала включите Главный узел 2"`); `port`/`port2` collision with each other or with a node / chain / bridge / unit / Telegram / System / Work Proxy port.
  - Turning `main2_enabled` off automatically resets `tun_slot = 1` and `chains_slot = 1`, hides Main Node 2 from `GET /api/state`, and stops it.
  - Turning `main2_enabled` on ensures the slot 2 chain (`"service": "system_tun_2"`, `"Главный узел 2"`, `port = port2`) exists and starts it.
  - Changing `tun_slot` (live) notifies the host (`settings.system_tun_retry`) to rebind the system TUN adapter to the chosen Main Node; changing `chains_slot` switches which Main Node serves chains (`via_main`, `@main` carrier port/status/ping, `parallel_paths`, `MockRuntime.main_cid`) and restarts affected chains in live mode.
- Chain fields: `system_tun: bool` (`true` for both slot 1 and slot 2), `main_slot: 1 | 2 | null`. For slot 2, `Chain.enabled` reflects `main2_enabled` and `PATCH /api/chains/{cid}` `{enabled}` updates `main2_enabled`. `GET /api/state` orders chains: Main 1, Main 2 (when enabled), Reserve 1, Reserve 2, then all other chains. `DELETE /api/chains/{cid}` returns 409 for both Main 1 and Main 2.
- `SYSTUN.direct` whitelist includes Main 1 (`port`) and, when `main2_enabled` is true and slot 2 exists, Main 2 (`port2`).
- UI: the row first with the plaque `systun-plaque` "Главный узел · TUN · :<port>" (`systun-onoff` вкл/выкл,
  `systun-current`), `data-systun="on"|"off"`; switched off - dim + `systun-open-settings`; in the detail
  `systun-off-banner` / `systun-banner-settings`; no chain yet - `systun-card` (placeholder). ⚙: `systun-section`
  [data-enabled], `systun-switch`, `systun-port`, `systun-port-save`, `systun-port-error`, `systun-tun-name`, `systun-hint`.
  Delete: `btn-list-delete` disabled, `menu-delete` disabled. Mock: `&systun=off`, `&systun=none`.
  e2e: `ui.systun.spec.ts` (mock), `api.systun.spec.ts` (sandbox).
- "Напрямую, мимо TUN" (addendum 16.11.2026): Chain `tun_bypass: bool` (chains_model.tun_bypass; the main node - always
  true). PATCH /api/chains/{cid} `{tun_bypass: bool}` → chains_model.set_tun_bypass → Chain; 409 for the main node, 422
  not bool. SYSTUN `direct: [{kind: "main"|"chain"|"node", id, name, socket, host, ips}]` - "Идут напрямую (белый
  список)": the main node (socket = system_tun.port), chains with the flag (their front port), nodes with instances.json
  `tun_bypass` (live - instances.json read only, sandbox - the main window sandbox nodes); `host` / `ips` from
  runtime/system_tun.json "direct" (live, when the core wrote it), else null / []. Node flag writes: main window
  `POST /api/main/overview/nodes/set {set:{tun_bypass}}` (op overview.set) and `PATCH /api/main/proxies/{sid}
  {tun_bypass}` (op proxies.update); rows / menu / card carry `tun_bypass`. UI: `chain-direct` ↗ in the list,
  `chain-detail-direct`, `menu-tun-bypass` (+ `menu-tun-bypass-note` "действует при включённом главном узле TUN"),
  ⚙ `systun-direct` / `systun-direct-row` [data-kind, data-id]; main window `ov-ctx-tun-bypass` (+`-note`),
  `ov-card-<sid>-direct`, `node-tun-bypass` (+`-note`, `-mark`), `proxies-direct-<sid>`. e2e: `main.tunbypass.spec.ts`.
- "Через главный узел" (17.11.2026): Chain `via_main: ViaMain | null` (server.systun_via) - the main node as the first
  link of the chain's topology, before hop 1. Not null only when the hop 1 node really dials its server through the
  system TUN: settings `system_tun.enabled`, the main node chain exists and can come up (`chains_model.system_tun_problem`
  is empty), the adapter is not stopped (live - runtime/system-tun/status.json of the helper, a stale heartbeat =
  stopped; sandbox - always running), the chain is not the main node, and its entry node (hop 1; with failover
  sub-chains - the bridge of the active unit; a group hop - its first proxy) is NOT past the TUN: not in
  `chains_model.tun_direct_plan` (hops of the main node, hops of chains "↗ мимо TUN"), no instances.json `tun_bypass`,
  no explicit `sendThrough`, not an AmneziaWG node bound by settings `awg_bind_interface`. A hop 1 node riding another
  chain (NODE `chain_bridge`) - that chain decides (`through` = its id). The chain's own xray talks only to 127.0.0.1,
  so its hops 2..N follow hop 1. `ViaMain = {chain, name, port, state, exit_ip, exit_country, ping_ms, error, tun:
  "running"|"starting", current: {sid,name}|null (hop 1 of the main node), entry: {sid,name}, through: cid|null}`.
  GET /api/state computes the context once for all chains. UI (ChainGraph): node `via-main` [data-state, data-chain]
  between "( + )" and hop 1 - badge TUN, name, `via-main-current` "выход: <hop 1 of the main node>", port; main node
  down/error - `via-main-down` "главный узел не работает - цепочка может не работать"; the state follows the main node
  chain in the list (SSE); a click opens the main node. Mock - the same rule (chain-2 shows it). e2e: `ui.systun.spec.ts`
  ("topology: …"), pytest `test_api.py::test_via_main_*`.
- "Through Главный TUN" & "Параллельный Главный узел" (25.11.2026):
  - Chain `through_main: bool` = `!system_tun && system_tun.enabled && !tun_bypass && !parallel_main`.
  - Chain `through_main_blockers: [{code, text, fixable, sid?}]`: empty when `through_main` is false or no blockers; otherwise lists anything blocking sequential routing through the Main Node TUN (`tun_stopped`, `node_tun_bypass`, `main_conflict`, `awg_bound`, `explicit_send_through`, `reserve_cycle`, `systun_problem`).
  - `PATCH /api/chains/{cid}` `{through_main: true}` (422 non-bool; 409 main node / reserve cycle / contradiction with `parallel_main: true` or `tun_bypass: true`, dry-validated **before touching `system_tun`**): automates full enablement — enables `system_tun` if off, clears `parallel_main` and `tun_bypass`, sets chain `auto=true`, clears entry node `tun_bypass` (live: host IPC `settings.system_tun_retry`; sandbox: mock node list), retries TUN adapter if stopped, starts/restarts main + target chain (live: mod client; sandbox: `MockRuntime.set_up`), and returns `{...Chain, automation: {actions: [str], warnings: [str]}}`. Host/mod unreachable or errors never return 500 (reported in `automation.warnings`).
  - `PATCH /api/chains/{cid}` `{through_main: false}` (409 main node): turns off sequential Main TUN (`tun_bypass = true`) and returns `Chain`.
  - `PATCH /api/chains/{cid}` `{parallel_main: true}` (409 main node / reserve cycle, dry-validated **before touching `system_tun`**): keeps `tun_bypass` derived true, auto-enables `system_tun` if off, sets chain `auto=true`, calls host IPC `settings.system_tun_retry` if TUN is stopped or was just enabled, starts/restarts main + target chain, and returns `{...Chain, automation: {actions, warnings}}` (host/mod errors → `warnings`, never 500).
  - `parallel_main` («Параллельный Главный узел») works on **ANY** chain (1-hop, ordinary multi-hop, On-Bridge), not just node-mode chains. `Chain.parallel_paths` is returned for ordinary chains too (from mod `STATE["parallel"]`, or synthesized from Main Node state + hop 0 status/`par` `"@main"`, or mock state). On ordinary chains, level 1 runs `hop1p0` + `hop1p1` (`MAIN_PARALLEL_ID = "@main"`) in `roundRobin` with fallback to reserves `lvl-1-2..m` → donor; internal `"@main"` is filtered out of `hops[0].parallel` and `par_carrier` reserve indices (so it is never duplicated as a generic reserve card) and does not count against `MAX_PARALLEL = 3`.
- "Прямой режим" (17.11.2026): the same chain `tun_bypass` (kept in the `⋯` dropdown `menu-tun-bypass` and list/subheader `↗ прямой` badge). PATCH {tun_bypass} is accepted for service On-Bridge chains too (their hops stay locked); after it the chain's `via_main` is null and the graph drops the main node. List mark `chain-direct` reads "↗ прямой". Mock viaMain: a mere member of the direct set is not direct - only the main node's own hops (On-Bridge chain-4 and chain-1 show the main node). e2e: `ui.systun.spec.ts` ("On-Bridge chain: …"), `api.systun.spec.ts`, pytest `test_api.py::test_patch_tun_bypass_of_a_service_onbridge_chain`.
- Direct set "Главный узел - прямые" (16.11.2026, build/system_tun_direct_api.md): hop 1 of the main node is auto-picked
  BY DEFAULT (a hop 1 with no sets; favorites sets the user chose for hop 1 are kept and walked by the auto-pick and
  ⏭, 17.11.2026 - `chains_model.main_hop1_user_sets`) from the service favorites set `"service": "system_tun_direct"` (settings "chains" → "sets"; `"auto": [sid]` - added
  by the probe, the other members - by hand). SYSTUN `direct_set: {nodes: [{sid, name, host, port, mode: "auto"|"manual",
  ok: true|false|null, ms, checked: ISO|null}], probing, checked: ISO|null, alive, warning, error}` and
  `direct_candidates: [{sid, name, host, port}]` (VLESS proxies outside the set). `error` = "нет узлов, работающих
  напрямую" for an empty set (the chain of the main node is not made, the TUN does not come up) or the error of the last
  probe; `warning` - fewer than 2 alive members. A failed probe removes an auto member, never a manual one.
  - POST …/direct/refresh → `{direct_set, direct_candidates}` with `probing: true`; the UI polls GET
    /api/settings/system_tun every ~2 s while `probing`. POST …/direct `{sid}` (400 - no sid / no such proxy / not VLESS),
    DELETE …/direct/{sid} (404 - not a member) → the same reply.
  - Live: GET is computed in the backend (chains_model.direct_set_view over settings + runtime/system_tun_direct.json of
    the core, read only; `probing` - the flag file runtime/system_tun_direct.request or a refresh asked from here until
    the probe result changes, at most 180 s). The writes go to the host: ops of host_web/settings.py
    `settings.system_tun_direct_refresh`, `_direct_add {sid}`, `_direct_remove {sid}` through the IPC (main_ui.ctx); their
    reply `direct_set` / `candidates` is returned as it is. 503 - vless2socks is not running, 501 - the running one is
    older (restart), 404 - code not_found, other refusals - 400 with the text of the host.
  - Sandbox: the set lives in the sandbox settings; the first switch-on (PUT enabled, no set yet) fills it with an
    imitated probe (stable per sid, about a quarter "does not answer"); refresh "runs" PROTO_PROBE_S seconds (2.5) and is
    applied at the next GET. POST /api/sandbox/reset drops the probe results.
  - UI ⚙: `systun-set` [data-probing, data-count], `systun-set-refresh` (disabled + spinner while probing),
    `systun-set-probing` / `systun-set-checked`, `systun-set-alive`, `systun-set-error`, `systun-set-warning`,
    `systun-set-list`, `systun-set-row` [data-sid, data-mode, data-ok=ok|fail|unknown] with `systun-set-mode`,
    `systun-set-result`, `systun-set-remove`; `systun-set-pick` (select of the candidates) + `systun-set-add`.
    Mock: `&direct=empty`, `&direct=one`, `&probe=<ms>`. e2e: `ui.systun.spec.ts`, `api.systun.spec.ts`.

### SSE /api/events
- `mod` `{up, version}` — at connect and on every change.
- `status` `{cid, ...runtime fields of Chain, hops:[{index,status,ping_ms,note,error,checking}], units:[...]}` — at connect for every
  chain, then only for chains whose runtime changed (polls VIEWS+STATE ~1 s).
- `changed` `{reason:"settings"|"chains"}` — the chain list / config changed outside (Tk window, app, another tab): refetch /api/state.
- `check` `{cid, index, state:"running"|"ok"|"fail", error?}` — globe / check progress (index -1 = whole chain).
- `chrome` `{cid, ok, error?}` — result of "◎ Chrome".
- sandbox: the same events; `status` carries `mock:true`.
- CPU (19.11.2026, no contract change): live, the snapshot behind `status`/`changed` is shared by all streams and rebuilt
  only when the mod VIEWS/STATE, the node list, checks or settings.json / instances.json / dup_vps.json changed (else at most
  every 1.5 s - some inputs, e.g. the system TUN status files, are not in the key). With a stream open the mod is polled every
  1 s (as before); with no `/api/events` and no `/api/main/events` stream open - every 15 s (REST reads still get a ≤1 s fresh
  answer, actions wake the poller). The web page closes both streams after 20 s hidden (minimized / tray) and reopens them
  when visible (+ refetch). `/api/main/events` while open - the intervals as before 19.11: host ping and loop tick 0.25 s,
  pollers app/log/overview/update 1 s, wsl 0.5 s, backup 3 s; a `navigate` emitted with no stream open is replayed to the
  next stream (≤15 s). The page draws its animations (chain graph traffic, status dots) only while visible
  (frontend lib/motion.ts).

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
| POST | /api/chains/{cid}/hops/{i}/parallel | `{sid?, sets?}` | "Резервный узел" in parallel with hop i (18.11.2026): `chains_model.add_parallel` (or `add_parallel_sets` when non-empty `sets: [set_id]` is passed, picking a fitting proxy from the union of those favorites sets and storing `parallel_sets[sid] = sets`) → hop `"parallel": [sid]` in settings → Chain; 409 with the reason (settings `parallel_nodes` off / proxy does not fit / no fitting proxy in sets / more than `meta.max_parallel` = 3). ANY hop of the row (18.11.2026, second round): hop 1 (also an app group, also of a chain with sub-chains / "Параллельный Главный узел" - every unit's xray gets the member next to its own bridge; never a sub-chain's bridge), the node hop, a socket hop, a reserved hop (their own socket / private copy stays member 0 of the level; next to them a node of its own process - AmneziaWG / OpenVPN - fits through its socket). The mod restarts the chain once with the new level |
| DELETE | /api/chains/{cid}/hops/{i}/parallel/{sid} | | removes it (and cleans up `parallel_sets[sid]`) → Chain; 404 - no such reserve node |
| POST / DELETE / PATCH | …/hops/0/parallel[/{sid}]?unit=<uid>, …/hops/0?unit=<uid> `{parallel}`, GET …/candidates?index=0&mode=parallel&unit=<uid> | | hop 1 of a chain with failover units (sub-chains / "Параллельный Главный узел", 18.11.2026 third round): EVERY unit has its OWN reserve list (at most 3) next to its own bridge - the main unit = hop 1 of the chain (no `unit`), a sub - `?unit=<uid>` (its hop 1, `chains_failover.unit_parallel`; answers with the unit's view). The bridge of another unit → 409 (`уже мост основной единицы / сабцепочки этой цепочки`); the same proxy may stand in the lists of several units. Storage: sub `"hop": {"parallel": [...]}` + `"par_own": true`; an older sub without `par_own` gets hop 1's list (it was shared by every unit) copied on read, merged with its own, nothing lost. The mod gives each unit's xray hops 2..N shared + its own hop 1 list (`chains_units._unit_par`) |
| GET / PUT | /api/settings/parallel_nodes | `{enabled: bool}` | ⚙ / chain header / main node plaque "Резервный узел" (settings `parallel_nodes`, no key - true): off - the members stay stored, every hop's `parallel_problem` says so (`active:false`, no "＋"), POST …/parallel → 409, the mod runs no level (each such chain restarts once); 422 - not a bool. GET /api/state carries `parallel_nodes` too |
| PATCH | /api/chains/{cid}/hops/{i} | `{parallel:[sid]}` | the whole list (each checked as POST; nothing changes on a 409) |
| GET | /api/chains/{cid}/candidates?index=i&mode=parallel | | picker for "＋ параллельно": every node with `problem` |
| (field) | Hop.watcher_hold, ParallelNode.watcher_hold, Unit.watcher_hold | | the Watcher's stop-list / pause of that node (`node_backoff`, runtime/watcher_backoff.json, read-only by `chains_model.watcher_hold`, re-read on change; 18.11.2026): `"узел в стоп-листе Watcher"` / `"узел на паузе Watcher до HH:MM"` / null. The chains' auto-pick never takes such a node (`pool_candidates` "why": hop pools, On-Bridge / unit bridges, re-picks; the lean start's spares skip it); a hop the user set (fixed / locked, a reserve node, a manual unit bridge) keeps its node and is only marked - the scheme shows "⛔ Watcher". 19.11.2026 (`chains_model.picked_hold`): a hop / unit that picks its node itself (auto, a dynamic bridge pool, not 🔒) LEAVES a held node for the time of the hold - it is never started for it, hop 1 / the unit re-picks another live node of its pool; none - it waits dead (a unit in killswitch, the main node / Р1 / Р2 - the donor; a plain chain stops, `reason=watcher_hold`); after the hold the node is in the pool again. Known gap: an auto hop 2..N leaves a live held node only when it fails |
| (field) | Chain.hops[i].parallel / parallel_problem | | `[{sid,label,type,country,flag,port,running,status,ping_ms,active,sets,set_names}]` (status / ping - the member's own probe, STATE `par`; `active:false` - stored but the hop cannot run it now; `sets` / `set_names` - bound favorites sets when added via `{sets}`) / why "＋" is off; SSE `status` hops carry `parallel` too |
| POST | /api/nodes/stop | `{port}` | "Остановить узел :port (тот же ключ WireGuard)": host NODE_STOP → `{ok, error?}` (sandbox: mock) |
| GET | /api/dedupe_awg | | preview: `{plan:[{keep, keep_name, drop:[sid], drop_names}], text}` (no key hashes) |
| POST | /api/dedupe_awg | | refs → keepers in chains + apps (merged save), then host NODE_DELETE → `{ok, refs, app_refs, deleted, refused, text}` |
| GET | /api/chains/{cid}/apps | | `[{sys, label, name, exe, instance, path, found, source, others}]` (path: app_paths.resolve like the Tk page; sandbox: stored path only) |
| POST | /api/open_path | `{path}` | live only: `explorer /select,<path>` → `{ok}` (403 unless the path is a program path from GET …/apps or settings "apps"); sandbox → `{ok:false, mock:true}` |
| POST | /api/chains/{cid}/focus | | mod FOCUS cid (lights the card in the Tk window) |

### Reserve node chain ("Резервный узел" as a service chain, 18.11.2026, docs/RESERVE_CHAIN_CONTRACT.md)

The reserve node is ONE ordinary chain with `"reserve_node": true` in settings `chains` (`chains_model.is_reserve_chain`
/ `reserve_chain` / `ensure_reserve_chain`): every chain endpoint works for it (hops, auto, sets, sub-chains / units,
`tun_bypass` = "Прямой режим", rename...). Its own port from CHAIN_PORTS (allocated when it is made). Made the first
time GET /api/state or PUT /api/settings/parallel_nodes `{enabled:true}` sees settings `parallel_nodes` on and no such
chain: the old `reserve_pool.nodes` migrate into it once (hop 1 - the first node, `reserve_pool.auto` - an auto hop over
all of them; one failover sub-chain per next node, priority kept; the pool's `nodes` are cleared, `default_all` stays);
an empty pool - a chain without hops. "Прямой режим" on at creation. Kept up by the chains mod (`chains_model.needed`)
while `parallel_nodes` is on and it has a hop; off - stopped, hidden from GET /api/state `chains` (`reserve_chain`:
null), never removed.

| Method | Path | Body | Result |
|---|---|---|---|
| (field) | Chain.reserve_node | | `true` - the reserve node chain; its `enabled` = settings `parallel_nodes` |
| (field) | state.reserve_chain | | the reserve chain id while `parallel_nodes` is on, else null |
| PATCH | /api/chains/{reserve cid} | `{enabled}` | = PUT /api/settings/parallel_nodes |
| PATCH | /api/chains/{reserve cid} | `{tun_bypass:false}` / `{parallel_main:true}` / `{through_main:true}` | 409 `RESERVE_CYCLE_OFF` while the main node holds "@reserve" (no cycle; validated before touching `system_tun`) |
| POST | …/hops/{i}/parallel, …?unit=, PATCH …/hops/{i} `{parallel}` | `{sid:"@reserve"}` | the member "@reserve" = "through the reserve node": the level's outbound into the reserve chain's local SOCKS port (`socket:<port>`, no dialerProxy, any level, several levels of one chain may have it); priority failover controlled by `chains_speed_preset` observatory (max/fast 5s → silent member out within ≤10 s, refused/exit immediately); the reserve chain not up → the member is dead. 409: the reserve chain itself (`RESERVE_SELF`), already there (`RESERVE_TWICE`), no reserve chain (`RESERVE_NONE`), the main node while the reserve chain rides it (`RESERVE_CYCLE`), `parallel_nodes` off |
| (field) | ParallelNode of "@reserve" | | `{sid:"@reserve", label: the reserve chain's name, type:"chain", port: its SOCKS port, running, status ("dead" while the reserve chain is not up, else the member probe), ping_ms, active, in_use, pool, reserve:true, chain: cid, state: the reserve chain's state, country/flag: its exit}` |
| GET | /api/chains/{cid}/candidates?index=i&mode=parallel | | the FIRST row is `{id/sid:"@reserve", name, proto:"chain", port, running, state, chain, reserve:true, problem, pool:null}` (whatever the `type` filter) |
| GET | /api/reserve | | `{chain: cid\|null, enabled, default_all, mode:"failover", name, port, state, max_level, applied:[{cid, name, hop, unit, via:"own"\|"pool"\|"reserve", state:"standby"\|"active"\|"dead", role, label, sids, labels, index, source, carrier}]}` - every level (hop 1 of a chain with units: one row per unit) with reserves: `reserve` - "@reserve" in its own list, `pool` - "@reserve" by `default_all`, `own` - only own reserve proxies. The reserve chain itself is not listed |
| PUT | /api/reserve | `{default_all: bool}` | settings `reserve_pool.default_all`: every level without its own list takes "@reserve" (not the main node in a cycle, never the reserve chain) → GET /api/reserve; 422 - not a bool / the old `nodes` / `auto` |
| POST | /api/reserve/apply | `{cid, hop?: int\|null, unit?: str\|null}` (`index` = legacy alias of `hop`) | add "@reserve" to hop `hop` / hop 1 of unit `unit` / (neither) every hop AND every unit's hop 1 (`chains_model.apply_reserve`) → `{applied:[{hop, unit}], skipped:[{hop, unit, reason}], chain, reserve}`; 404 no chain / hop / unit; 409 `parallel_nodes` off / the reserve chain itself / no reserve chain |
| DELETE | /api/reserve/apply | the same body | remove "@reserve" from those lists → the same shape (`applied` = removed) |

The chains mod: `chains_watcher.parallel_members` turns "@reserve" into `("@reserve", "socket:<reserve port>")` (the
reserve chain of the current step; left out while it has no port, for itself, in a cycle); `chain_runtime._add_levels`
makes it a socks outbound to 127.0.0.1:<port> without dialerProxy (checked with `xray run -test`). STATE `par` rows carry
`sid:"@reserve"`. `hop_parallel_nodes` (never "@reserve") feeds node starts / ref counts / bridge claims / the TUN
direct plan.

### Reserve node 2 ("Резервный узел 2", 18.11.2026, docs/RESERVE2_DONOR_CONTRACT.md §1.2)

A second reserve chain, stored with `"reserve_node": 2` in settings `chains` (older code reads it as an ordinary chain).
Its member id is `"@reserve2"`. Everything about "@reserve" above stays the same, byte for byte. Р2 is switched on by
settings `reserve2: {enabled, default_all}` (no key - both false), and only while `parallel_nodes` (the general
reserve switch) is on too. It is made with no hops and no migration, with Прямой режим on and a port in 1900-1999.
When off it is stopped and hidden, never removed. One hop may hold both "@reserve" and "@reserve2" (user decision
18.11.2026). Refused: the same id twice, a reserve on itself, a cycle.

| Method | Path | Body | Semantics |
|---|---|---|---|
| (field) | Chain.reserve_node / Chain.reserve_slot | | `true` for Р1 and Р2 (both pinned, cannot be removed); `reserve_slot`: `1` / `2` / null |
| (field) | Chain.enabled of Р2 | | the final switch: `parallel_nodes` AND `reserve2.enabled` |
| (field) | state.reserve_chain2, state.reserve2, state.donor_nodes | | Р2's id while its final switch is on, else null; `reserve2` - the stored `{enabled, default_all}`; `donor_nodes` - see below |
| (order) | state.chains | | the main node, Р1, Р2, then the rest; Р2 is hidden while off |
| GET / PUT | /api/settings/reserve2 | `{enabled: bool}` | → `{enabled}` (stored). true - make Р2 (if there is none), allocate its port, start it (sandbox: mock); false - stop and hide it. 422 - not a bool |
| PATCH | /api/chains/{r2} | `{enabled}` | = PUT /api/settings/reserve2 (never touches `parallel_nodes`) |
| DELETE | /api/chains/{r2} | | 409 `RESERVE2_LOCKED` |
| PATCH | /api/chains/{rk} | `{tun_bypass:false}` / `{parallel_main:true}` / `{through_main:true}` | 409 `RESERVE_CYCLE_OFF` / `RESERVE2_CYCLE_OFF` / `RESERVE_LOOP` while the main node reaches Rk, directly or through the other reserve (Главный → Р1 → Р2; validated before touching `system_tun`) |
| POST | …/hops/{i}/parallel (`?unit=`), PATCH …/hops/{i} `{parallel}` | `{sid:"@reserve2"}` | like "@reserve"; 409: `RESERVE2_SELF`, `RESERVE2_TWICE`, `RESERVE2_NONE`, `RESERVE2_OFF`, `RESERVE2_CYCLE`, `RESERVE_LOOP` ("цикл резервов: {path} - …", e.g. Р2 → Р1 while Р1 holds "@reserve2"), `PAR_OFF`, `PAR_FULL` (both ids count toward the 3 per level) |
| (field) | ParallelNode of "@reserve2" | | the same shape as "@reserve" with `chain: <r2>`, `reserve:true`; new field `slot: 1\|2` on both |
| GET | …/candidates?mode=parallel | | row 0 `"@reserve"` (as before); row 1 `"@reserve2"` only while `reserve2.enabled` is stored true; both carry `slot` |
| GET | /api/reserve?n=1\|2 | | no `n` = `n=1`; the same answer + `n`, `sid` ("@reserve" / "@reserve2"), `donors` (DonorRow[] that reserve chain holds). `applied` for slot n: `via:"reserve"` - its own id in the level's list, `"pool"` - by that slot's `default_all`, `"own"` - anything else (the other slot included); Rn itself is not listed |
| PUT | /api/reserve?n=2 | `{default_all}` | → settings `reserve2.default_all` (never `reserve_pool`); `nodes` / `auto` → 422 |
| POST / DELETE | /api/reserve/apply?n=2 | the same body (`n` may be in the body; the query wins) | 409: `PAR_OFF`, `RESERVE2_OFF`, `RESERVE2_SELF`, `RESERVE2_NONE`; `skipped` may carry `RESERVE2_TWICE` / `RESERVE_LOOP` |
| (any) | `n` not 1 / 2 | | 422 `"n: 1 или 2"` |

`default_all` never gives reserves to a reserve chain. Р1 ↔ Р2 only explicitly and in one direction. Mock:
`MockRuntime.reserve_cids {1,2}` / `reserve_ons {1,2}` (`reserve_cid` / `reserve_on` = slot 1); "@reserve2" is alive
only while Р2 is up. Chains mod: `Watcher.reserve_rcs {1,2}` (`reserve_rc` = slot 1), `parallel_members` →
`socket:<port of the slot>`.

### Out-of-queue donor ("Донор прокси вне очереди", 18.11.2026, docs/RESERVE2_DONOR_CONTRACT.md §2.4)

When a level of the main node or of an enabled Р1/Р2 is fully dead (its own proxy and every reserve) for
`DONOR_HOLD_S` = 6 s, the chains mod temporarily lends the working proxy of another chain. The donor is not written to
settings and is not counted toward the 3 reserves. It is the LAST rung of the ladder. It is released once the level's
own members have been ok for `DONOR_RELEASE_S` = 60 s. Settings `donor_nodes` (bool, no key - true) does not depend on
`parallel_nodes`. Recipients only: the main node and the reserve chains.

DonorRow: `{key ("<hop>" / "u:<uid>"), hop, unit: str|null, sid, label, type, country, flag, from_chain, from_name,
from_hop, mode:"member"|"via", since, status:"ok"|"dead"|"unknown", ping_ms, in_use: bool|null}`.

| Method | Path | Body | Semantics |
|---|---|---|---|
| (field) | Hop.donor / Unit.donor | | DonorRow \| null - the donor this level holds now |
| (field) | Chain.donors | | DonorRow[] (recipients only; otherwise `[]`) |
| (field) | Chain.lent | | `[{hop, sid, to_chain, to_name, to_hop, to_unit, in_use}]` - this chain's proxies lent out now |
| (field) | Hop.par_carrier / Chain.par_reserve | | while the donor carries the level: `par_carrier = len(stored list) + 1`; `par_reserve` has its row with `donor:true`. The donor never appears in Hop.parallel or in the candidates |
| (SSE) | status | | the same `donors` / `lent` / `hop.donor` |
| GET / PUT | /api/settings/donor_nodes | `{enabled: bool}` | → `{enabled}`; off - the mod releases every donor (sandbox: the mock drops them); 422 - not a bool |
| GET | /api/donors | | `{enabled, hold_s, release_s, rows: [DonorRow + {cid, name}]}` - every donor held now |
| POST | /api/sandbox/donor | `{cid, hop, unit?, dead: bool}` | sandbox only (live → 409 "режим live: песочницы нет"). `dead:true` - the mock marks that level dead and calls `chains_model.donor_pick` over the mock states → `{donor: DonorRow\|null, problem: str\|null}` (problem: not a recipient, `donor_nodes` off, no live donor); `dead:false` - the level is alive again, its donor is released → `{donor:null, problem:null}`. 404 - no chain / hop / unit; 422 - a bad body. `/api/sandbox/reset` clears donors and dead levels |

Mock: `MockRuntime.donors {cid: {key: {...}}}`, `dead_levels {cid: {key}}`. A proxy lent once is not lent again in the mock (in live Watcher, when `main_reserve_shared_vless` is on and no distinct donor is left, Main and Р1/Р2 may fall back to sharing a sole working VLESS donor).

### Shared VLESS for Main & Reserve nodes (23.11.2026, docs/SHARED_VLESS_MAIN_RESERVE_CONTRACT.md)

Allows the Main node (System TUN) and Reserve nodes (Р1/Р2) to share and gradually converge on working VLESS proxies (staggered one-at-a-time switches after confirmed end-to-end connectivity on donor ready or subchain switch, plus reserve stability signals after `RESERVE_STABLE_SIGNAL_S` waking donors and subchains to obtain a real working VLESS proxy). Ordinary chains, same-chain units and non-VLESS protocols (WG/AWG/OVPN) stay strictly exclusive. Settings `main_reserve_shared_vless` (bool, no key - `true`).

| Method | Path | Body | Semantics |
|---|---|---|---|
| (field) | state.main_reserve_shared_vless | | `bool` (settings `main_reserve_shared_vless`, default `true`) |
| (field) | Chain.shared_vless | | `{stable_since: ISO\|null, signaled_at: ISO\|null, signaled_sid: str\|null, converging_to: str\|null, state: str\|null}` \| `null` (live: `STATE[cid]["shared_vless"]`; sandbox: mock) |
| (SSE) | status / changed | | `status` carries `shared_vless`; toggling `main_reserve_shared_vless` emits `changed` |
| GET / PUT | /api/settings/main_reserve_shared_vless | `{enabled: bool}` | → `{enabled}`; 422 on non-bool (`"yes"`, `1`, `{}`, `null`) |
| POST | /api/sandbox/reset | | resets `main_reserve_shared_vless` to `true`, `chains_speed_preset` to `"max"`, and clears mock `shared_vless` |

### TelegramProxy chains (`Chain.telegram_proxy` & Overview `sys:telegram`)

Any chain (including service chains) can be marked as a Telegram Proxy via `PATCH /api/chains/{cid}` `{telegram_proxy: bool}` (strict boolean, 422 on non-bool; calls `chains_model.set_telegram_proxy`, saves, and triggers `after_write()`). Cloned chains do not inherit `telegram_proxy`.
- `Chain.telegram_proxy: bool` is returned on all chain responses (`GET /api/state`, `PATCH /api/chains/{cid}`, etc.).
- Overview (`GET /api/main/overview/state` with `mode="group:sys:telegram"`): chains with `telegram_proxy: true` appear after plain TelegramProxy proxy cards as read-only `CardRow` entries with `is_chain: true`, `chain_id: "<cid>"`, `sid: "chain:<cid>"` (excluded from `visible` and from `header.members` so bulk node ops never touch chains; counted in `header.count`, `header.count_text`, and `GET /api/main/overview/tab_picker` for `sys:telegram`; tracked in Overview `rev`). Node ops ignore/refuse `chain:*` sids cleanly.

### Speed presets ("Скорость проверок", ⚙ of "Моды → Цепочки", 19.11.2026)

How often the chains mod checks health / fails over. One setting, `chains_speed_preset` in settings.json
(`"max"` | `"fast"` | `"eco"` | `"min"`, no key or unknown value - `"max"`). The single source of truth is
`vless2socks/chain_speed.py` (`PRESETS`, `summary()`). `"max"` matches the original constants except the observatory: 5s, not 2s (19.11.2026, CPU).

| id | label | probe_every_s (active path / main node) | reserve_every_s (reserves / parallel members) | observatory (Резервный узел levels, chain_runtime) | front_observatory (burstObservatory, chain_front) | watcher_s (watcher step) | cpu_pct (v2s background, % of all cores) |
|---|---|---|---|---|---|---|---|
| max | Максимальная | 10 | 10 | 5s | 10s | 20 | 5–22 |
| fast | Быстрая | 20 | 30 | 5s | 10s | 20 | 4–20 |
| eco | Экономная | 30 | 150 | 10s | 20s | 30 | 3–18 |
| min | Минимальная | 60 | 600 | 30s | 30s | 60 | 2–16 |

When a change takes effect:
- `probe_every_s`, `reserve_every_s` and `watcher_s` apply immediately. The mod re-reads the preset (cached for at
  most 2 s, re-parsed only when settings.json changes), so it needs no restart.
- `observatory` and `front_observatory` are written into the xray config. They take effect at the next start of
  that chain's xray. `pending_restart` shows chain xrays still running with another preset's interval.
  `POST .../apply` restarts them.
- In every preset these are noticed at once: an xray / node process exiting (EXIT_HOOKS), a refused connection,
  a network change or wake-up. The preset only changes how fast a SILENT death (no answer) is noticed.

Preset object (`presets[]`): `{id, label, probe_every_s: float, reserve_every_s: float, observatory_s: int,
observatory: "5s", front_observatory_s: int, front_observatory: "10s", watcher_s: float, cpu_pct: [lo, hi],
summary}`.

`summary` holds whole seconds. Computed by `chain_speed.summary`, with FAIL_SPAN_S = 20, probe timeout = 6, tick = 2,
observatory timeout = 5:
- `detect_silent_s` = probe_every_s + 20 + 6 + 2: worst case before a silent death of the active path / main node
  moves the chain to its reserve (killswitch / via-main out). Values: max 38, fast 48, eco 58, min 88.
- `detect_silent_min_s` = 26: the best case.
- `reserve_stale_s` = reserve_every_s: how old a standby reserve's last verdict can be. Reserves are re-probed AT ONCE
  when the active path fails.
- `observatory_exclusion_s` = observatory_s + 5: a silent level member leaves the xray ladder within this. Values: max 10, fast 10, eco 15, min 35.
- `front_exclusion_s` = front_observatory_s × 2 (sampling) + 5: the same for the front's via-main / par-*.
- `watcher_s`: the watcher step.
- `cpu_text`: `"5–22 %"`. cpu_pct are estimates by the measurement of 19.11.2026 (live system, ~20 units, window
  minimised; lo - calm network, hi - unstable): they depend far more on the network than on the preset.
- `instant`: `["выход процесса xray / узла", "соединение отклонено (refused)", "смена сети / пробуждение"]`.

| Method | Path | Body | Semantics |
|---|---|---|---|
| GET | /api/settings/chains_speed | | `{preset: id, default: "max", presets: [Preset] (slider order max → min), pending_restart: bool, stale: [cid]}`. `stale` lists the running chains whose xray (plain / front / unit) still carries another preset's observatory interval. Only chains with "Резервный узел" levels or a front have one. Live: read from runtime/mods/chains/*/config.json + a live pid. Sandbox: every running mock chain while the preset differs from the one last applied (in memory) |
| PUT | /api/settings/chains_speed | `{preset: id}` | Stores `chains_speed_preset` and sends REFRESH to the mod. Returns the GET shape, usually with `pending_restart: true` if chains run. 422 - unknown preset / missing |
| POST | /api/settings/chains_speed/apply | | "Применить сейчас": the chains mod (`RESTART <cid>...` on its control port) restarts the xray of every `stale` chain on its next step: the plain chain, or the front and all its units. **Connections of those chains drop for a moment** (a few seconds while the xray restarts). Returns the GET shape + `restarted: [cid]`. The restart is asynchronous, so `pending_restart` may stay true for a few seconds (re-GET). Nothing stale → `restarted: []`, no restart. 503 - the chains mod is down; 409 - an older mod without RESTART ("перезапустите мод"). Sandbox: marks the preset applied, `restarted` = the stale mock chains |
| POST | /api/sandbox/reset | | sandbox only: also resets `chains_speed_preset` to `"max"` and clears applied-preset tracking |

Mod control verb: `RESTART <cid> [<cid> ...]` → `{"ok": true, "queued": [cid], "unknown": [cid]}`
(`Watcher.restart_chains`: on the step thread, the sig is dropped and the runner of sub-chains is stopped; log
`reason=speed_preset`).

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
