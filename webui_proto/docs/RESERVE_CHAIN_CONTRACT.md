# Резервный узел как служебная цепочка (контракт, 18.11.2026)

Решение пользователя: Резервный узел переработать полностью по образцу Главного узла (chain-22): это полноценная
служебная цепочка со своими звеньями, авто, наборами, Прямым режимом, сабцепочками/единицами отказоустойчивости —
вся кастомизация обычной цепочки.

Продолжение: [RESERVE2_DONOR_CONTRACT.md](RESERVE2_DONOR_CONTRACT.md) - «Резервный узел 2» (`"@reserve2"`,
`reserve_node: 2`, settings `reserve2`) и «Донор прокси вне очереди» (settings `donor_nodes`). Всё про Р1 в этом
документе остаётся в силе.
Совместное использование и плавное схождение Главного и Резервных узлов (Р1/Р2) на рабочих VLESS-прокси описаны в [SHARED_VLESS_MAIN_RESERVE_CONTRACT.md](SHARED_VLESS_MAIN_RESERVE_CONTRACT.md) (settings `main_reserve_shared_vless`, по умолчанию `true`).
Решение пользователя 18.11.2026 (там же §1.1): через «＋ резерв» на одно звено (и в список единицы / сабцепочки) можно
поставить до двух резервных узлов - "@reserve" и "@reserve2"; запрещены повтор того же id, сам на себя и цикл. Уровень
Главного узла / Резервного узла, мёртвый целиком (в т.ч. "@reserve"), может получить донора (там же §2) - в сам
`hop.parallel` он не пишется. Узел на паузе / в стоп-листе Watcher авто-звено резервной цепочки не берёт и уходит с него
(`chains_model.picked_hold`, 19.11.2026; webui_proto/API.md, поле `watcher_hold`).

## Модель
- Служебная цепочка с флагом `reserve_node: true` (как у Главного узла его служебный флаг). Одна на систему.
  Свой локальный порт (SOCKS/HTTP) из обычного диапазона цепочек. Имя по умолчанию «Резервный узел».
- Включение: существующий `PUT /api/settings/parallel_nodes {enabled}` и пункт в ⚙ меню модов / ⚙ цепочек.
  enabled=true -> цепочка создаётся при первом включении (если её нет) и запускается; enabled=false -> останавливается
  и скрывается из списка (НЕ удаляется), резервы не применяются.
- `/api/state`: `reserve_chain: "<cid>" | null`, `parallel_nodes: bool`; у цепочки в списке `reserve_node: true`.
  Цепочка доступна во всех обычных эндпоинтах /api/chains/{cid}/... (звенья, авто, сабцепочки, units, direct и т.д.).
- Резерв уровня: в `hop.parallel` (и в per-unit списках) допустим спец-id `"@reserve"` = «через Резервный узел»
  (outbound уровня -> SOCKS локального порта резервной цепочки). Остальные id — как сейчас (узлы).
  Режим как сейчас: только при отказе основного, по приоритету. Скорость failover задаёт пресет скорости (ниже):
  отказ с отказом соединения / выход процесса - сразу, молчащий участник - за observatory + 5 с (max: 10 с).
- `reserve_pool.default_all=true` -> уровни без своих резервов получают `"@reserve"` (а не узлы пула).
- Миграция: старый `reserve_pool.nodes` (узлы по приоритету) -> звено 1 резервной цепочки (первый узел)
  + сабцепочки по одному узлу на каждый следующий (приоритет сохраняется). `reserve_pool.auto` -> авто звена.
  Пул-страница ReservePage заменяется деталью цепочки (ChainDetail) + блоком «Резервный узел» (см. ниже).
- Резервная цепочка не может ссылаться на "@reserve" сама на себя (409), и не берёт резервом Главный узел циклом.
- `GET /api/reserve` -> `{chain: cid|null, enabled, default_all, applied: [{cid, name, hop, unit?, via: "own"|"pool"|"reserve", state: "standby"|"active"|"dead"}]}`
- `PUT /api/reserve {default_all}`; `POST /api/reserve/apply {cid, hop?: int, unit?: str}` — без hop: ко всем
  звеньям цепочки добавить "@reserve"; `DELETE /api/reserve/apply {cid, hop?, unit?}` — снять.
- Кандидаты резерва (`.../candidates?mode=parallel`) первым пунктом отдают `{"sid":"@reserve", "name":"Резервный узел", ...статус цепочки}`.

## UI
- Список цепочек: карточка «Резервный узел» сразу после Главного узла (закреплена), такого же вида как карточка
  Главного узла (плашка «‖ Резервный узел · :порт · вкл», сейчас: <мост/выход>, звенья, +N сабцепочек, статус, IP).
- Деталь: обычный ChainDetail (схема, звенья, авто, сабцепочки, единицы, Итог) + сверху/снизу блок
  «Резервный узел»: режим (только при отказе), «Резерв по умолчанию для всех узлов», «Где применён», «Применить»
  (ко всем узлам цепочки / к узлу…). Плашка на Главном узле «‖ Резерв · вкл» — ссылка на эту цепочку.
- В схеме других цепочек резерв "@reserve" — карточка «‖ Резервный узел» с переходом в цепочку, статус активен/ожидание.

## Изменения бэкенда (18.11.2026, бэкенд-агент; подробности — API.md, раздел «Reserve node chain»)
- Флаг в цепочке: `reserve_node: true` (в settings и в Chain JSON у каждой цепочки, у обычных `false`). `enabled` резервной
  цепочки = settings `parallel_nodes`; `PATCH /api/chains/{rid} {enabled}` = `PUT /api/settings/parallel_nodes`.
- Создание: при первом `GET /api/state` или `PUT /api/settings/parallel_nodes {enabled:true}`, когда `parallel_nodes`
  включён, а цепочки нет (мод цепочек сам её не создаёт, только запускает). Порт выделяется сразу (1900–1999).
  Пустой старый пул -> цепочка БЕЗ звеньев (`hops: []`): не запускается, "@reserve" у других мёртв, пока не добавят звено.
  После миграции `reserve_pool.nodes` очищается (`default_all` остаётся). Ответ `PUT /api/settings/parallel_nodes`
  по-прежнему `{enabled}` (id цепочки — в `/api/state.reserve_chain`).
- Выключено: `reserve_chain: null`, цепочки нет в `state.chains`, но `/api/chains/{rid}/...` работает. Порядок в списке:
  Главный узел, Резервный узел, остальные. `DELETE` -> 409 «Резервный узел нельзя удалить - выключите…».
- «Прямой режим» (`tun_bypass`) у новой резервной цепочки включён. Защита от цикла (вместо запрета вообще): Главный
  узел может взять "@reserve", только пока резервная цепочка идёт мимо него (Прямой режим вкл и нет «Параллельный Главный узел»),
  иначе 409 «цикл: …»; пока у Главного узла стоит "@reserve", выключить Прямой режим (`tun_bypass: false`) или включить
  «Through Главный TUN» (`through_main: true`) / «Параллельный Главный узел» (`parallel_main: true`) у резервной цепочки ->
  409 (проверяется до изменения `system_tun`); `default_all` Главному узлу в цикле "@reserve" не даёт. Сама на себя — 409 «Резервный узел
  не может быть резервом самого себя» (и в своих сабцепочках тоже).
- "@reserve" можно ставить на НЕСКОЛЬКО уровней одной цепочки (и в списки единиц); на уровень — не больше 3 резервов вместе
  с ним. Строка ParallelNode для него: `{sid:"@reserve", label:<имя цепочки>, type:"chain", port, running, status,
  ping_ms, active, in_use, pool, reserve:true, chain:<rid>, state:<состояние цепочки>, country/flag: её выход}`;
  `status` = "dead", пока резервная цепочка не `up`.
- Кандидаты `mode=parallel`: первая строка `{id:"@reserve", sid:"@reserve", name, proto:"chain", port, running, state,
  chain, reserve:true, problem, pool:null}` (фильтр `type` её не убирает).
- `GET /api/reserve`: `{chain, enabled, default_all, mode:"failover", name, port, state, max_level, applied:[…]}`;
  строка applied: `{cid, name, hop, unit, via, state, role, label, sids, labels}`; `unit` = null у обычного звена, у
  звена 1 цепочки с сабцепочками — строка на КАЖДУЮ единицу (включая основную, её id). `via`: "reserve" — "@reserve"
  в своём списке, "pool" — "@reserve" от `default_all`, "own" — только свои узлы-резервы. Сама резервная цепочка не
  перечисляется.
- `PUT /api/reserve`: только `{default_all}`; `nodes` / `auto` -> 422 (пул заменён цепочкой). `state.reserve_pool`
  остаётся (legacy, после миграции `nodes: []`).
- `POST|DELETE /api/reserve/apply {cid, hop?, unit?}` (`index` — старый синоним `hop`): без hop и unit — все звенья И
  звено 1 каждой сабцепочки. Ответ: `{applied:[{hop, unit}], skipped:[{hop, unit, reason}], chain:<Chain>, reserve:<GET
  /api/reserve>}`. 404 — нет цепочки/звена/единицы; 409 (POST) — выключено / это сама резервная цепочка / её нет.
- Снять с конкретного звена можно и старым `DELETE /api/chains/{cid}/hops/{i}/parallel/@reserve` (`?unit=` для единиц).

## Пресет скорости и observatory уровней (19.11.2026)
- Лестница уровня с "@reserve" / "@reserve2" / узлами-резервами - observatory xray `probeInterval` из пресета
  `chains_speed_preset` (`chain_speed.observatory_interval()`): max 5s (было 2s), fast 5s, eco 10s, min 30s. Молчащий
  участник уходит из лестницы за интервал + таймаут observatory 5 с: max / fast 10 с (было 7), eco 15 с, min 35 с.
  Front («Параллельный Главный узел», burstObservatory): max / fast 10s, eco 20s, min 30s, sampling 2. На обычных
  цепочках (1-hop / multi-hop без front) `parallel_main: true` работает на звене 1 через `_add_levels` с внутренним
  `MAIN_PARALLEL_ID = "@main"` (`hop1p0` + `hop1p1` в `roundRobin`, fallback на резервы `lvl-1-2..m` -> донор; `"@main"`
  не пишется в `hop.parallel` и не расходует лимит `MAX_PARALLEL = 3`). Таблица пресетов -
  `vless2socks/chain_speed.py` `_TABLE`, docs/main/api_settings.md; замеры CPU - docs/CPU_PROFILE.md.
- Интервал пишется в конфиг только при старте xray цепочки; цепочки со старым интервалом - `stale` / `pending_restart`
  в `GET /api/settings/chains_speed`, «Применить сейчас» (`POST /api/settings/chains_speed/apply`) перезапускает их
  (разрыв соединений на несколько секунд). max <-> fast цепочки устаревшими не делает (интервалы те же).
- `chain_speed` не читается -> `chain_runtime.PAR_PROBE_INTERVAL` "5s", `chain_front.PAR_PROBE_INTERVAL` "10s".
- Интервалы burstObservatory front не меняем (решение 19.11.2026: ~0.13 % на front при 10s, ~0.06 % при 20/30s).
