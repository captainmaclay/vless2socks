# Контракт: «Резервный узел 2» и «Донор прокси вне очереди» (18.11.2026)

Продолжение `RESERVE_CHAIN_CONTRACT.md`. Р1 = Резервный узел 1, Р2 = Резервный узел 2, Главный = Главный узел (System TUN).
Продолжение (23.11.2026): [SHARED_VLESS_MAIN_RESERVE_CONTRACT.md](SHARED_VLESS_MAIN_RESERVE_CONTRACT.md) — общие VLESS-прокси Главного и Р1/Р2 (`main_reserve_shared_vless`), постепенное схождение после подтверждённого e2e (в т.ч. при получении донора или смене на сабцепочку), fallback-шаринг единственного VLESS-донора и сигналы устойчивости резервов донорам и сабцепочкам.

## 0. Опора в коде
- Р1: `chains_model.RESERVE_ID="@reserve"`, `RESERVE_NODE_KEY="reserve_node"` (chains_model.py:1278-1288); `is_reserve_chain` (`is True`, :1291), `reserve_member_problem` (:1314), `ensure_reserve_chain` (:1336), `apply_reserve` (:1375), `pool_levels` (:1222); normalize оставляет один флаг (:233-320); цикл через Главный - `set_parallel_main`/`set_tun_bypass` (:3835, :3859); `needed()` (:4085).
- Лестница failover уровня: `chain_runtime._add_levels` (vless2socks/chain_runtime.py:440-525): член 0 = свой прокси, затем резервы 1..3 по порядку; на звене 1 при `parallel_main: True` (25.11.2026) используется внутренний `MAIN_PARALLEL_ID = "@main"`: `hop1p0` (свой прокси) + `hop1p1` (сокет Главного узла) делят трафик в `roundRobin`, а при падении обоих `lvl-1` уходит в fallback на резервы `lvl-1-2..m` -> донор (`"@main"` не хранится в `hop.parallel` и не расходует лимит `MAX_PARALLEL = 3`); observatory по пресету скорости (`chain_speed`, max = 5 с с 19.11.2026, было 2 с); селектор `hop<k>p<j>` префиксный -> членов <= 9; смена состава -> signature -> перезапуск (chains_watcher.py:898-907).
- Состав уровня: `Watcher.parallel_members` (mods/chains/chains_watcher.py:1014-1079), `"@reserve"` -> `socket:<порт Р1>` из `self.reserve_rc` (:497-501); звено 1 - BridgeClaims пропуск (:1062-1065). Сабцепочки: `chains_units.keep` (chains_units.py:919-939).
- Детект «мёртв»: (а) уровень с членами - STATE `par` из `_probe_parallel` (:1081-1122), `par_active` - первый живой; (б) без членов - `_check` (:1505-1584) -> `_repick_hop`/`_rotate_bridge`; (в) звено 1 без живого `via` - ветка `if not via` (:760-789) -> `_repick_hop1` (:1331), у Главного далее `_fallback_via` (:1361; `_fb_sid` - образец временной подмены только в памяти).
- API: `runtime.from_view` (webui_proto/backend/runtime.py:92-145) -> `server.parallel_json`/`par_carrier`/`par_reserve_json` (server.py:755-936). Mock: `MockRuntime.reserve_cid/reserve_on/levels_fn` (runtime.py:335-339, :403-429).

## 1. ЗАДАЧА 1 - Резервный узел 2

### 1.1 Модель: слоты (N=2)
| | Р1 (без изменений) | Р2 |
|---|---|---|
| спец-id в `hop.parallel`/единицах | `"@reserve"` | `"@reserve2"` |
| флаг в settings `chains[]` | `reserve_node: true` | `reserve_node: 2` (int; старый код `is True` видит обычную цепочку - откат безопасен) |
| включение | `parallel_nodes` (bool, деф. true) - ОБЩИЙ выключатель резервов | `reserve2: {"enabled": bool=false, "default_all": bool=false}` |
| итоговое «вкл» | `parallel_nodes` | `parallel_nodes AND reserve2.enabled` |
| default_all | `reserve_pool.default_all` | `reserve2.default_all` |
| имя | «Резервный узел» (не менять) | «Резервный узел 2» |
| порт | 1900-1999 | так же |
| Прямой режим при создании | вкл | вкл |
| миграция | `reserve_pool.nodes` | нет, `hops: []` |

chains_model.py (часть A):
```
RESERVE2_ID = "@reserve2"; RESERVE_IDS = (RESERVE_ID, RESERVE2_ID); RESERVE_SLOTS = (1, 2)
RESERVE2_KEY = "reserve2"; RESERVE2_CHAIN_NAME = "Резервный узел 2"
reserve_id(slot) -> str;  slot_of_id(sid) -> int (0 - не резерв)
reserve_slot(chain) -> 0|1|2           # true -> 1, 2 -> 2
is_reserve_chain(chain) -> bool        # ЛЮБОЙ слот
reserve_chain(data, slot=1)
rsvs_of(data) -> {1: rc|False, 2: rc|False}
reserve_settings(slot, get=None) -> {"enabled": итог, "stored": bool, "default_all": bool}
ensure_reserve_chain(data, nodes=(), enabled=None, pool=None, create=True, slot=1)
apply_reserve(chain, hop=None, unit=None, add=True, rsv=None, enabled=None, front=None, slot=1, rsvs=None, data=None)
uses_reserve(chain, slot=None); main_uses_reserve(data, slot=None)
reserve_member_problem(chain, rsv=None, slot=1, data=None)
reserve_loop(data, chain, slot) -> str   # "" - цикла нет, иначе RESERVE_LOOP
hop_parallel_nodes(h)                    # без ВСЕХ RESERVE_IDS
pool_levels(chain, nodes=(), apps_data=None, pool=None, enabled=None, rsv=None, rsvs=None, data=None)
        -> {i: ["@reserve", "@reserve2"]}  # слоты с default_all по порядку; НИКОГДА для is_reserve_chain(chain)
parallel_candidate_problem(..., rsv=None, rsvs=None, data=None)  (+ add_parallel / set_parallel / level_parallel)
chains_failover.unit_parallel_problem(..., rsv=None, rsvs=None, data=None)
```
Без `rsvs` -> `{1: rsv}`: старые вызовы ведут себя по-старому.

Правила:
- normalize: по одной цепочке на слот. Р1 - первая `reserve_node is True`, Р2 - первая `reserve_node == 2` (не Главный, не On-Bridge, не Р1). Из своих звеньев/сабцепочек Rk удаляется только собственный id; чужой слот остаётся.
- `needed()`: Rk запущен, пока `reserve_settings(k).enabled` и есть звено. `remove()`: ни Р1, ни Р2 удалять нельзя.
- Граф циклов `reserve_loop`: рёбра `X -> Rk` (X держит `@reserve_k` явно или через default_all), `Rk -> Главный` (если `reserve_rides_main(Rk)`). Ребро `chain -> R_slot` запрещено, если из R_slot достижим `chain` (Р1<->Р2, Главный->Р1->Р2->Главный, Rk через Главный).
- `set_tun_bypass(off)` / `set_parallel_main(on)` / `through_main: true` у Rk - 409 (проверяется до изменения `system_tun`), если Главный достигает Rk прямо или транзитивно (прямой Главный->Р1 - прежний `RESERVE_CYCLE_OFF`).
- default_all резервным цепочкам резервы не даёт; перекрёстно Р1<->Р2 - только явно и в одну сторону.
- <= 3 резерва на уровень, спец-id считаются (`MAX_PARALLEL`).
- Решение пользователя 18.11.2026: через «＋ резерв» на одно звено (и в список единицы / сабцепочки) можно поставить ДО ДВУХ резервных узлов - "@reserve" и "@reserve2" (Р2 включён в ⚙); запрещены только повтор того же id, сам на себя и цикл.

Тексты (старые не трогать):
`RESERVE2_LOCKED="Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)"`,
`RESERVE2_SELF="Резервный узел 2 не может быть резервом самого себя"`,
`RESERVE2_NONE="Резервный узел 2 ещё не создан - включите «Резервный узел 2» (⚙)"`,
`RESERVE2_OFF="«Резервный узел 2» выключен - включите его (⚙)"`,
`RESERVE2_TWICE="Резервный узел 2 уже стоит резервом этого звена"`,
`RESERVE2_CYCLE`/`RESERVE2_CYCLE_OFF` (как у Р1 с «Резервный узел 2»),
`RESERVE_LOOP="цикл резервов: {path} - такой резерв никогда не поднимется"` (path: «Главный узел → Резервный узел → Резервный узел 2 → Главный узел»).
Хелпер `reserve_text(slot, kind)`, kind ∈ {locked, self, none, off, twice, cycle, cycle_off}.

### 1.2 API (часть B) - всё Р1 байт в байт сохраняется
| Метод / поле | Контракт |
|---|---|
| `Chain.reserve_node` | `true` у Р1 и Р2 (одинаковый вид, закреплена, не удаляется) |
| `Chain.reserve_slot` | `1 \| 2 \| null` (новое) |
| `Chain.enabled` у Р2 | `reserve_settings(2).enabled` |
| `/api/state` | + `reserve_chain2: cid\|null` (null, пока итог Р2 выкл), + `reserve2: {enabled, default_all}` (хранимые), + `donor_nodes: bool`; `reserve_chain`, `parallel_nodes`, `reserve_pool` как есть |
| порядок `state.chains` | Главный, Р1, Р2, остальные; Р2 скрыт, пока выкл |
| `GET /api/settings/reserve2` | `{enabled}` (хранимое) |
| `PUT /api/settings/reserve2` | `{enabled: bool}` -> `{enabled}`; true - создать (если нет), порт, запустить (sandbox - mock); false - остановить и скрыть; 422 не-bool |
| `PATCH /api/chains/{r2}` `{enabled}` | = `PUT /api/settings/reserve2` |
| `PATCH /api/chains/{rk}` `{tun_bypass:false}` / `{parallel_main:true}` / `{through_main:true}` | 409 `RESERVE_CYCLE_OFF`/`RESERVE2_CYCLE_OFF`/`RESERVE_LOOP` (до изменения `system_tun`) |
| `DELETE /api/chains/{r2}` | 409 `RESERVE2_LOCKED` |
| `POST …/hops/{i}/parallel` (`?unit=`), `PATCH …/hops/{i}` `{parallel}` | `{sid:"@reserve2"}`; 409: `RESERVE2_SELF`, `RESERVE2_TWICE`, `RESERVE2_NONE`, `RESERVE2_OFF`, `RESERVE2_CYCLE`, `RESERVE_LOOP`, `PAR_OFF`, `PAR_FULL` |
| ParallelNode `"@reserve2"` | форма как у `"@reserve"` (server.py:792-805), `chain:<r2>`, `reserve:true`; новое поле `slot: 1\|2` у обеих |
| `GET …/candidates?mode=parallel` | строка 0 `"@reserve"` (как сейчас), строка 1 `"@reserve2"` (только если `reserve2.enabled` хранится true); + `slot` |
| `GET /api/reserve?n=1\|2` | без `n` = `n=1`; ответ как сейчас + `n`, `sid`, `donors` (§2.4); applied для слота n: `via:"reserve"` (свой id в своём списке), `"pool"` (default_all этого слота), `"own"` (прочее, вкл. чужой слот); сама Rn не перечисляется |
| `PUT /api/reserve?n=2` | `{default_all}` -> `reserve2.default_all`; `nodes`/`auto` -> 422 |
| `POST\|DELETE /api/reserve/apply?n=2` | тело как сейчас (`n` и в теле, query главнее); 409: `PAR_OFF`, `RESERVE2_OFF`, `RESERVE2_SELF`, `RESERVE2_NONE`; в skipped возможен `RESERVE_LOOP` |
| `n ∉ {1,2}` | 422 `"n: 1 или 2"` |

Mock-рантайм: `reserve_cids: {1,2}`, `reserve_on: {1,2}`; старые атрибуты - свойства слота 1; `"@reserve2"` жив только при `up` у Р2.

### 1.3 Мод (часть C)
- `Watcher.step`: `self.reserve_rcs = {1: rc|False, 2: rc|False}` (`rsvs_of`); `self.reserve_rc` = слот 1 (на него опирается test_api.py:1487).
- `parallel_members`: `sid ∈ RESERVE_IDS` -> `socket:<порт слота>`; пропуск, если у слота нет порта или `reserve_member_problem(chain, rc, slot, data)` непуст. `pool_levels(..., rsvs=…, data=…)`.

### 1.4 UI (часть D), testid
Компоненты Р1 получают проп `slot`; для слота 1 testid не меняются.
| Где | Р1 | Р2 |
|---|---|---|
| строка списка | `chain-row[data-reserve="1"]` | `chain-row[data-reserve="2"]` сразу после Р1 |
| плашка карточки | `rsvchain-plaque`, `rsvchain-onoff`, `rsvchain-current` | те же в строке Р2 + `data-slot="2"` |
| плашка у Главного | `rsv-plaque` | `rsv2-plaque` (`data-on`, `data-chain`), только при `reserve2.enabled` |
| блок детали | `rsvchain-block` и все `rsvchain-*` | те же + `data-slot="2"`; `rsvchain-enabled-switch` -> `/api/settings/reserve2` |
| член в схеме | `rsv-node[data-reserve-chain="1"]` | `rsv-node[data-reserve-chain="2"]` |
| пикер «＋ резерв» | `picker-node[data-reserve-chain="1"]` | `picker-node[data-reserve-chain="2"]` в той же `picker-rsv-group` |
| ⚙ цепочек | `rsvnodes-section/-switch/-count` | `rsv2-section` (`data-on`), `rsv2-switch`, `rsv2-hint`; при выкл `parallel_nodes` - disabled + `rc2_need_main` |
| ⚙ модов | `mods-rsv-row/-rsv/-rsv-open/-rsv-hint` | `mods-rsv2-row`, `mods-rsv2`, `mods-rsv2-open`, `mods-rsv2-hint` |

Тексты: `rc2_card="Резервный узел 2"`, `rc2_locked`, `rc2_off_note`, `rc2_need_main="Сначала включите «Резервный узел» - общий выключатель резервов"`, `rsv2_mode_on/off`, `rsv2_plaque="‖ Резерв 2"`.
Mock: Р2 = `chain-91`; `?rsv2=1` (вкл, одно звено), `?rsv2at=<cid>:<hop>`, `?rsv2default=1`, `?rsv2chain=down`.

## 2. ЗАДАЧА 2 - Донор прокси вне очереди

### 2.1 Решения
- Получатели: только Главный и включённые Р1/Р2 (`donor_recipient(chain)` = `is_system_tun or is_reserve_chain`).
- Триггер: уровень i (звено или звено 1 единицы) получателя мёртв целиком >= `DONOR_HOLD_S=6` с:
  (а) уровень с членами - в `par[i]` все `ok=false` (свой, резервы 1..3, `@reserve`/`@reserve2`, default_all);
  (б) без членов - `_check` даёт `hops[i]=false` и у авто-звена `_repick_hop`/`_rotate_bridge` никого не нашёл;
  (в) звено 1 без живого `via` - уже не помогли `_repick_hop1` (и у Главного `_fallback_via`);
  (г) цепочка с единицами - звено 1 мёртво, если у фронта нет eligible единиц; звенья 2..N - как (а)/(б).
- «Вне очереди» = донор НЕ записан ни в одну очередь (не в settings, не в лимит 3, из чужой цепочки). В лестнице он ПОСЛЕДНИЙ: не обгоняет свой и резервы 1..3 (решение 18.11: свой, 1, 2, 3; страна выхода сама не меняется). Ожил свой/резерв - xray сам возвращается без перезапуска.
- Отдаётся прокси (sid), не порт чужой цепочки -> нет рёбер в графе цепочек, циклов, спора за сессию ключа.
- Хранение: только память Watcher (`self._donors`), как `_fb_sid`; нет записи в settings.json, `_set_hop_ref`, BridgeClaims-claim, NODE_START/STOP чужого узла.
- Снятие: (1) штатный член уровня непрерывно `ok` >= `DONOR_RELEASE_S=60` с -> снять, перезапуск, `reason=donor_release`; (2) донор `ok=false` >= `DONOR_HOLD_S` при мёртвых остальных -> плохой на `DONOR_BAD_S=120` с, следующий, `reason=donor_rotate`; (3) `donor_problem` непуст -> снять сразу; (4) сменились звенья получателя (`_hops_key`) -> снять все; (5) выключено `donor_nodes` -> снять все.
- Включение: settings `donor_nodes`, bool, ПО УМОЛЧАНИЮ true. Не зависит от `parallel_nodes` (обходит `PAR_OFF`), но Р1/Р2 при выкл `parallel_nodes` не запущены и донора не получают.
- Режимы: `member` - дополнительный последний член лестницы (`_add_levels` без изменений, до 4 членов); `via` - только случай (в) для обычной цепочки (звено 1 через сокет донора, как `_fb_sid`). `via` для единиц - не в v1; для единиц `member` - в `par1` основной единицы, если её мост запущен.

### 2.2 Модель (часть A, чистые функции chains_model.py)
```
DONOR_KEY = "donor_nodes"; DONOR_HOLD_S = 6.0; DONOR_RELEASE_S = 60.0; DONOR_BAD_S = 120.0
donor_enabled(get=None) -> bool                       # нет ключа -> True
donor_recipient(chain) -> bool
donor_sources(data, states, nodes, skip_cid="") -> list[dict]   # {sid, cid, name, hop, unit, ms, country, mode_hint}
donor_problem(chain, index, sid, nodes=(), apps_data=None, data=None, unit=None) -> str
donor_pick(data, chain, index, nodes, apps_data, states, unit=None, skip=(), lent=()) -> Optional[dict]
    # -> {sid, from_cid, from_name, from_hop, mode:"member"|"via", ms}
```
`states` (строит C из `Watcher.chain_state`): `{cid: {"ok": bool|None, "running": bool, "hops": [bool|None], "par": {"<i>": [{"sid","ok","ms","main","active","donor"?}]}, "units": [{"id","ok","ms","active"}], "cands": {"<i>": [{"sid","ok","ms"}]}, "ping_ms": int|None}}`.
«Рабочий прокси» цепочки X - то, что несёт её уровень j: строка `par` с `active=true`, иначе `ref` звена; X running, `ok`, `hops[j]=true`, `kind=="proxy"`, `sid ∉ RESERVE_IDS`, звено j не `hop_reserve`; у front-цепочек ещё `ref` единиц с `ok`.
`donor_problem`: сначала `parallel_candidate_problem(chain, index, sid, nodes, apps, enabled=True)`, сверху:
`DONOR_NOT_RECIPIENT="донор - только для Главного и Резервных узлов"`,
`DONOR_RESERVED="ключ зарезервирован цепочкой {name} (приватные копии) - донором не годится"`,
`DONOR_WG_URL="WireGuard / AmneziaWG по ссылке: один ключ - один сеанс, донором не годится"` (на 2..N только VLESS/SOCKS5 по URL; WG/AWG/OpenVPN - только через сокет запущенного узла при `own_process_member`),
`DONOR_RIDES="узел едет по цепочке {name} - донором не годится"`,
`DONOR_NOT_RUNNING="донором звена 1 может быть только запущенный узел"`,
`DONOR_HELD` = `watcher_hold(sid)`.
Ранжирование `donor_pick`: не из `skip`; не в `lent` (в Watcher при включённом `main_reserve_shared_vless` сначала ищется отдельный донор с полным `lent`, а если свободных нет — допускается повторный подбор с разделением единственного рабочего VLESS-донора между Главным и Р1/Р2; не-VLESS не делятся); для последнего звена - та же страна выхода, что у мёртвого; звено того же типа (1 из 1, 2..N из 2..N); меньше `ms`; порядок цепочек в data.

### 2.3 Мод (часть C)
- `Watcher`: `self._donors: {cid: {key: Donor}}` (key `"<i>"` или `"u:<uid>"`), `self._dead_since`, `self._alive_since`, `self._donor_bad: {(cid,key): {sid: t}}`, под `self._lock`.
- Детект: `_probe_parallel` (а), `_check` (б), ветка `if not via` (в), `chains_units` (г). Назначение: `_restart_why[cid]="reason=donor: hop k <sid> from <from_cid>"`, `sigs.pop`, `wake`.
- `parallel_members(..., donor_key=None)`: донор в конец уровня `(sid, url|socket:<port>)`, без BridgeClaims-проверки; в `extra["parallel_urls"]` - `f"{i}:donor:{sid}:{u}"`. `via` - как `_fallback_via`.
- STATE: строка донора в `par[i]` с `{"donor": true}`; `STATE[cid]["donor"] = {key: {"sid","from","from_name","from_hop","mode","since","ok","ms","active"}}`.
- Логи: `"<cid>: donor hop k: <sid> from <from_cid> (level dead N s); reason=donor"`, `donor_release`/`donor_rotate`/`donor_drop`.
- chain_runtime.py: логика та же; assert `members <= 9`, комментарий `_add_levels` (донор - член 4).

### 2.4 API (часть B)
| Метод / поле | Контракт |
|---|---|
| `DonorRow` | `{key, hop, unit: str\|null, sid, label, type, country, flag, from_chain, from_name, from_hop, mode:"member"\|"via", since, status:"ok"\|"dead"\|"unknown", ping_ms, in_use: bool\|null}` |
| `Hop.donor` / `Unit.donor` | `DonorRow \| null` |
| `Chain.donors` | `DonorRow[]` (у получателей; иначе `[]`) |
| `Chain.lent` | `[{hop, sid, to_chain, to_name, to_hop, to_unit, in_use}]` |
| `Hop.par_carrier` | с донором - `len(stored)+1`; `Chain.par_reserve` включает донора с `donor:true` |
| SSE `status` | те же `donors`/`lent`/`hop.donor` |
| `/api/state` | `donor_nodes: bool` |
| `GET/PUT /api/settings/donor_nodes` | `{enabled}`; 422 не-bool |
| `GET /api/donors` | `{enabled, hold_s, release_s, rows: [DonorRow + {cid, name}]}` |
| `GET /api/reserve?n=k` | `donors: DonorRow[]` |
| `POST /api/sandbox/donor` | только sandbox (live -> 409 «режим live: песочницы нет»); `{cid, hop, unit?, dead: bool}` - mock помечает уровень мёртвым и зовёт `chains_model.donor_pick` по mock-состояниям; ответ `{donor: DonorRow\|null, problem: str\|null}`; `dead:false` снимает; `/api/sandbox/reset` чистит |
Mock: `MockRuntime.donors`, `dead_levels`. Кандидаты донора не показывают.

### 2.5 UI (часть D), testid
| Где | testid |
|---|---|
| схема получателя | `donor-node` - последняя карточка лестницы: `data-hop`, `data-unit`, `data-sid`, `data-from`, `data-mode`, `data-status`, `data-in-use`; «донор: <прокси> из <цепочки>»; клик -> цепочка-донор |
| схема донора | `donor-lent` на звене: «отдан: <получатель>» (`data-to`) |
| список | `chain-donor` (`data-count`) у получателя, `chain-lent` у донора |
| блок Р1/Р2 | `rsvchain-donors` > `rsvchain-donor` (`data-hop`, `data-sid`, `data-from`) |
| ⚙ цепочек | `donor-section` (`data-on`), `donor-switch`, `donor-hint` |
| ⚙ модов | `mods-donor-row`, `mods-donor` |
Тексты: `donor_badge(p,c)="донор: ${p} из ${c}"`, `donor_lent(t)="отдан донором: ${t}"`, `donor_setting="Донор прокси вне очереди"`, `donor_hint="Если у Главного или Резервного узла звено мертво (свой прокси и все резервы), временно взять живой прокси другой цепочки; вернуть, когда своё проработает минуту"`, `donor_on/off`.
Mock: `?donor=<cid>:<hop>[:<sid>[:<from>]]` (деф. `chain-0:0`), `?donorvia=1`, `?donoroff=1`.

## 3. Части (файлы не пересекаются)
| Часть | Владеет | Содержание |
|---|---|---|
| A. Модель | `chains_model.py`, `chains_failover.py`, новый `webui_proto/backend/test_reserve2_donor_model.py` | §1.1, §2.2 + юнит-тесты |
| B. API | `webui_proto/backend/server.py`, `runtime.py`, `test_api.py`, `webui_proto/API.md`, `docs/RESERVE_CHAIN_CONTRACT.md`, `frontend/src/gen/*` (только через `tools/gen_types.py`) | §1.2, §2.4, mock, sandbox; в конце test_api.py `from test_reserve2_donor_model import *` и `from test_donor_watcher import *  # noqa` |
| C. Мод | `mods/chains/chains_watcher.py`, `mods/chains/chains_units.py`, `vless2socks/chain_runtime.py`, новый `webui_proto/backend/test_donor_watcher.py` | §1.3, §2.3 |
| D. Фронт | `webui_proto/frontend/src/**` кроме `gen/`, `frontend/TESTIDS.md` | §1.4, §2.5 |
| E. E2E | новые `e2e/tests/api.reserve2.spec.ts`, `ui.reserve2.spec.ts`, `api.donor.spec.ts`, `ui.donor.spec.ts`; в `helpers.ts` только новые ключи `TID` | старые spec не правятся |

## 4. Риски и как исключены
1. Приоритет 18.11 / страна выхода - донор только при полной смерти уровня и последним; предпочтение той же страны.
2. Живы `@reserve*`/default_all - это члены уровня, уровень не мёртв.
3. Авто-подбор/fast/наборы - донор только после неудачи `_repick_hop`/`_rotate_bridge`/`_repick_hop1`/`_fallback_via`; `_set_hop_ref` не зовётся; смена ref -> снятие.
4. `MAX_PARALLEL`, селектор - донор не хранится, членов <= 4, assert <= 9.
5. NODE_RESERVE / приватные копии - `DONOR_RESERVED`, `DONOR_WG_URL`.
6. BridgeClaims - займ без claim, держатель не меняется; потеря моста -> снятие.
7. Единицы - сначала переключение фронта; донор только без eligible единиц, в `par1` основной.
8. Циклы через Главный - донор = прокси, не порт; `DONOR_RIDES`; `reserve_loop` для Р1<->Р2; страховка в `parallel_members`.
9. Авто-цикл через default_all - default_all не даёт резервов резервным цепочкам.
10. `tun_bypass` - Р2 создаётся с Прямым режимом; выкл при достижимости из Главного - 409.
11. Перезапуски - добавление на мёртвом уровне; снятие - один перезапуск после 60 с.
12. Совместимость Р1 и e2e - всё Р1 неизменно; Р2 по умолчанию выкл; доноры в sandbox только через `/api/sandbox/donor`; `Watcher.reserve_rc` сохранён.
13. Откат - `reserve_node: 2` старый код видит обычной цепочкой; `"@reserve2"` старым Watcher пропускается.
14. `parallel_nodes` выкл - Р1/Р2 скрыты; донор только Главному.
