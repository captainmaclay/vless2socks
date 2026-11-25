## Настройки, Локализация, шапка, трей
(агент settings, фаза C, 14.11.2026; требования - req_settings_misc.md, решения - SPEC.md 2.6, 2.9, 2.11, 2.12)

Вкладки: `#/settings` (Tk "⚙️ Опции": карточки O1b-O10 + панель трея), `#/localization` (радио en/ru). Шапка оболочки
`src/main/shared/HeaderBar.tsx`: WorkSpace, счётчик, "Обновить <ver>", RestartServices (split-кнопка + меню флагов),
⟳ обновить интерфейс, "Старый вид" (окно Tk), журнал (`LogPanel`), меню трея. Раскладки окна O1a (пресеты, Ctrl+1..5)
не переносятся (SPEC 2.9) - только флаг пропорций окна Tk. Заводской сброс (ввод DELETE) - вкладка Бэкап (агент backup).

Все записи - через хост (`settings.apply` вызывает те же обработчики Tk и синхронизирует Tk-переменные/поля),
бэкенд settings.json не пишет. Ошибки: `bad_args` 422, `token` 403, `not_found` 404, `host_down` 503, остальное 409
`{detail}`. В песочнице ответы с `mock: true`, реестр/процессы/окна не трогаются.

### Эндпоинты app (/api/main/app/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /app/state | | APPSTATE (op `app.state`) |
| POST | /app/refresh | | `{}` - ⟳ шапки Tk (`manual_refresh_ui`: Обзор, карточки модов, блокировки маршрутов, REFRESH модам); прокси не перезапускаются |
| POST | /app/show | | `{hidden:false}` - показать окно Tk (как IPC SHOW / трей "Показать окно") |
| POST | /app/hide | | `{hidden:true}` - окно Tk в трей; без трея 409 `no_tray` (закрытие завершило бы приложение) |
| POST | /app/exit | `{confirm:true}` | `{exiting:true}` - danger-операция с токеном (`runtime/web_token`); хост отвечает и через 300 мс `_exit` (все прокси останавливаются). Без confirm 422 |
| GET | /app/log?after=&limit= | | `{lines:[{seq,ts,text}], next}` - кольцевой буфер журнала хоста (500 строк; `app._log` оборачивается при первом вызове app.*/settings.*) |
| GET | /app/services/flags | | `{flags:{wsl,work,system,telegram}}` |
| PUT | /app/services/flags | `{wsl?,work?,system?,telegram?}` (bool) | `{flags}` - те же Tk-переменные, что меню ▼ и трей, + settings `restart_*`; 422 при пустом/не-bool |
| POST | /app/services/restart | `{only?: "wsl"\|"work"\|"system"\|"telegram"}` | `{started:true, which:[..]}`; без only - по флагам; 409 `busy` "перезапуск уже идёт", 409 `nothing` "Выберите хотя бы один сервис для перезапуска.", 422 неизвестный сервис |
| GET | /app/workspaces | | `{current, all, items:[{id,name,count}]}` |
| PUT | /app/workspace | `{id}` ("" - все прокси) | как GET /app/workspaces; 404 нет WorkSpace |

APPSTATE = `{version, lang, hidden, counts:{total, running, healthy, all, scope}, workspace:{id,name}|null,
update:{available, version, downloading}, services:{busy, flags:{wsl,work,system,telegram}},
watchdog:{enabled, status, recovering, text}, tray:{supported, icon:"gray"|"green"|"yellow"|"red", title}, frozen,
log_seq}`. counts - по показанному WorkSpace (как `count_label` Tk), `all` - все узлы.

### Эндпоинты options (/api/main/options...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /options | | OPTIONS (op `settings.get`) |
| PATCH | /options | `{<key>: value, ..., confirm_geo_off?: true}` | OPTIONS + `applied:{key: "now"\|"host"\|"restart"}` (+ `tg_port:{state:"applied"\|"applying"\|"failed", port}` при смене TG-порта). Все ключи проверяются до записи (422 с русским текстом). `sp_chain_geo_block:false` без `confirm_geo_off` -> 409 code `confirm` с текстом предупреждения |
| POST | /options/reset | `{key:"reconnect_intervals"\|"telegram_proxy_port"}` | OPTIONS (дефолт `10, 15, 30, 60, 120, 180, 30` / 9910); иначе 422 |
| GET | /options/tg_link | | `{url:"tg://socks?server=127.0.0.1&port=N"}` (копирует фронт, тост с url) |
| GET | /options/onbridge/plan | | `{plan:[{sid,name,port,proto,action:"chain"\|"skip",why,note}], chain, skip}` (`app._onbridge_migrate(dry_run=True)`) |
| POST | /options/onbridge/migrate | `{confirm:true}` | `{dry_run:false, plan, backup, done, skip, errors}` - бэкап instances.json + settings.json, ничего не перезапускается; без confirm 422 |

OPTIONS = `{values:VALUES, meta:{start_port:{min:1024,max:55535,default:1080}, tg_port:{min:1024,max:65535,default:9910},
rotation:{min:0,max:200,defaults:{vless:15,awg:5}}, reconnect_default, autostart_supported, layouts:[{key,title,w,h}],
applied:{key:mode}}, parsed:{reconnect_intervals:[int]}, tg:{port, listen_port, running}}`.

| Ключ (VALUES) | Тип / проверка | applied | Применение на хосте |
|---|---|---|---|
| window_aspect_lock | bool | host | `aspect_lock_var` + `_apply_aspect_lock` |
| sp_pin_top | bool | host | `sp_pin_top_var` + `_on_pin_top_toggled` (refresh_overview) |
| sp_chain_geo_block | bool; выкл. только с `confirm_geo_off` | host | `_on_chains_geo_block_toggled(ask=yes)` (REFRESH моду chains) |
| proxy_start_port | целое 1024..55535 ("Введите число 1024–55535") | now | `subscriptions.set_start_port` + поле Tk |
| force_port_takeover | bool | now | settings + чекбокс Tk |
| launch_at_startup | bool; 422 если автозапуск не поддерживается | host | `_set_launch_at_startup` (HKCU Run, в изолированном запуске реестр не трогается) + трей |
| start_minimized_tray | bool | restart | `_set_start_minimized_tray` + трей |
| reconnect_intervals | строка; хотя бы одно целое >0, иначе 422; хранится как текст, `parsed` - целые >0 | now | settings + поле Tk |
| auto_rotation_vless_count / _awg_count | целое, clamp 0..200 | now | `auto_rotation.set_count` + Spinbox Tk |
| lean_startup | bool; нет ключа = true | now | settings (`chains_model.LEAN_KEY`): Watcher держит из пулов цепочек только используемые + запасные (SYSTEM_PROFILE_SPEC.md 27.7, 16.11.2026); полный эффект на ОЗУ - после перезапуска |
| chains_bridge_reserve | целое, clamp 0..10 (`meta.chains_reserve`) | now | settings: запасных кандидатов на цепочку при экономном старте |
| startup_extra_reserve | целое, clamp 0..50 (`meta.extra_reserve`) | restart | settings (`auto_rotation.EXTRA_KEY`): сколько прокси запустить при старте сверх модели N+M ротации (UI показывает модель «15+5» рядом) |
| telegram_proxy_port | целое 1024..65535 ("Введите порт 1024–65535"); чужой занятый -> "Порт N занят" | host | `apply_telegram_port` (диспетчер переоткрывает listener в фоне; итог виден по `tg.listen_port`) |
| restart_wsl / _work_proxy / _system_proxy / _telegram_proxy | bool | host | флаги RestartServices (Tk-переменные) |
| wsl_watchdog_enabled | bool | host | settings + `wsl_watchdog.set_enabled` + трей |
| webui_default | bool; нет ключа = true | now | settings (`webui_default`) + `webui_default_var` Tk, если есть; читает хост при каждом открытии окна (15.11.2026: окна хоста и модов по умолчанию открываются в веб-виде, выкл - Tk). Не ключ трея |

### Эндпоинты localization
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /localization | | `{lang, languages:[{code:"en",label:"🇬🇧 English (По умолчанию)"},{code:"ru",label:"🇷🇺 Русский (Исходный)"}]}` |
| PUT | /localization | `{lang}` | как GET; неизвестный код 422. Хост: `lang_var` + `app._apply_language` (окно Tk, трей, ряд модов перестраиваются). Тексты SPA остаются русскими (SPEC 2.11) |

### Эндпоинты tray
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /tray | | `{supported, icon, title, items:[ITEM], values:{launch_at_startup, start_minimized_tray, wsl_watchdog_enabled, restart_wsl, restart_work_proxy, restart_system_proxy, restart_telegram_proxy}}` - зеркало `_build_tray_menu` (тексты из i18n хоста) |
| PATCH | /tray | `{<ключ из values>: bool, ...}` | как GET + `applied`; через `settings.apply`; другие ключи 422 |
| POST | /tray/action | `{id:"show"\|"restart_services"\|"restart_telegram"\|"mod:<id>"}` | show -> `{hidden:false}`; restart_* -> как /app/services/restart; mod -> `{opened:id}` (404 нет мода). `{id:"exit", confirm:true}` -> app.exit (danger, токен); без confirm 422 | Веб подписывает пункт show как "🪟 Старый вид (Tk): показать окно" (явный путь к Tk; app.show должен оставаться Tk).

ITEM = `{id, text, checked?, enabled, visible, default?, danger?, children?}`; id: show, mods (children `mod:<id>`, скрыт
без модов), launch_at_startup, start_minimized_tray, restart_services, restart_telegram, wsl_watchdog, rs (children
rs_wsl, rs_work, rs_system, rs_telegram), exit.

### Операции хоста WEB (host_web/app.py, host_web/settings.py)
| op | tk | danger | args | ответ |
|---|---|---|---|---|
| app.ping | нет | | | `{api, version}` |
| app.state | да | | | APPSTATE |
| app.refresh | да | | | `{}` |
| app.show / app.hide | да | | | `{hidden}`; hide без трея -> `no_tray` |
| app.exit | да | да | `{confirm:true}` | `{exiting:true}` |
| app.log_tail | нет | | `{after?, limit?}` (limit 1..500) | `{lines, next}` |
| app.services_flags | да | | `{flags?}` | `{flags}` |
| app.services_restart | да | | `{only?}` | `{started, which}`; коды `busy`, `nothing`, `bad_args` |
| app.workspace_list / app.workspace_set | да | | `{id}` у set | `{current, all, items}` |
| settings.get | да | | | OPTIONS |
| settings.apply | да | | `{values:{..}, confirm_geo_off?}` | OPTIONS + applied (+ tg_port); коды `bad_args`, `confirm` |
| settings.reset | да | | `{key}` | OPTIONS + applied |
| settings.tg_link | нет | | | `{url}` |
| settings.onbridge_plan / settings.onbridge_migrate | да | | `{confirm:true}` у migrate | см. эндпоинты |
| localization.get / localization.set | да | | `{lang}` у set | `{lang, languages}` |
| tray.get / tray.set / tray.action | да | | `{values}` / `{id}` | см. эндпоинты |

### SSE (/api/main/events)
- `app` - APPSTATE при подключении и при каждом изменении (опрос `app.state` раз в 1 с, без `log_seq`); фронт кладёт его
  в кэш `["main","app","state"]` (шапка, кнопка RestartServices busy -> "Готово").
- `log` `{lines:[{seq,ts,text}]}` - новые строки журнала хоста (опрос `app.log_tail` раз в 1 с; при перезапуске хоста
  нумерация начинается заново).

- `options` `{keys:[...]}` - после успешных PATCH /options, POST /options/reset, PATCH /tray: другие открытые окна
  перечитывают настройки и трей (useOptions).
- `navigate` `{tab, sub}` - POST /api/main/navigate (см. API_MAIN.md), обрабатывает MainApp.

### data-testid
Настройки: `settings-page`, `opt-aspect-lock`, `opt-sp-pin-top`, `opt-onbridge-migrate` (`onb-dialog`, `onb-plan-row`
[data-action], `onb-empty`, `onb-confirm`, `onb-cancel`), `opt-geo-block`, `opt-start-port`, `opt-start-port-save`,
`opt-start-port-status` [data-tone], `opt-force-port`, `opt-launch-startup`, `opt-start-tray`, `opt-webui-default`, `opt-reconnect`,
`opt-reconnect-reset`, `opt-reconnect-status`, `opt-reconnect-parsed` [data-parsed], `opt-rot-vless`, `opt-rot-awg`,
`opt-tg-port`, `opt-tg-port-reset`, `opt-tg-port-status`, `opt-tg-link`, `opt-tg-listen`, `opt-applied` [data-applied],
`opt-footer`; подтверждения `confirm-dialog`, `confirm-yes`, `confirm-no`.
Трей: `tray-panel`, `tray-icon` [data-icon], `tray-item-<id>` [data-checked], `tray-switch-<id>`, `tray-run-<id>`; в шапке
`hdr-tray`, `hdr-tray-menu`, `trm-<id>`.
Локализация: `localization-page`, `lang-group` [data-lang], `lang-en`, `lang-ru` (role radio, data-state, aria-checked).
Шапка: `hdr`, `hdr-workspace`, `hdr-ws-menu`, `hdr-ws-all`, `hdr-ws-<id>`, `hdr-count` [data-total, data-running],
`hdr-update`, `hdr-restart` [data-busy], `hdr-restart-menu`, `rs-menu`, `rs-flag-<svc>`, `rs-run-<svc>`, `rs-hint`,
`hdr-refresh`, `hdr-oldview`, `hdr-log`, `hdr-log-unseen`; журнал `log-panel` [data-open], `log-line`, `log-empty`,
`log-clear`, `log-close`.

e2e: `e2e/tests/main.settings.spec.ts` (11 тестов: карточки, стартовый порт, TG-порт, интервалы, ротация, гео-блок,
On-Bridge, синхронизация с треем, выход с подтверждением, локализация, шапка/RestartServices/журнал).
unittest: `tests/test_host_web_settings.py` (19).

## Главный узел: набор "Главный узел - прямые" и retry TUN (16–25.11.2026)
Блок настроек главного узла живёт в окне Цепочек (⚙, `components/Settings.tsx`), эндпоинты - в `backend/server.py`
(не `/api/main`): `GET /api/settings/system_tun` (поля `direct_set`, `direct_candidates`),
`POST /api/settings/system_tun/direct/refresh`, `POST /api/settings/system_tun/direct {sid}`,
`DELETE /api/settings/system_tun/direct/{sid}`. Формат, поведение live / sandbox, data-testid - `webui_proto/API.md`,
раздел "Main node", пункт "Direct set". Запись в live идёт через ops хоста `settings.system_tun_direct_refresh /
_direct_add / _direct_remove` (host_web/settings.py), чтение - локально из settings и `runtime/system_tun_direct.json`.

### Операция хоста `settings.system_tun_retry` (25.11.2026)
Сервер-маршрутизируемая операция хоста (`host_web/settings.py`, `tk=True`, не danger; вызывается из `backend/server.py`,
внесена в `SERVER_ROUTED` в `webui_proto/backend/test_parity.py`, без маршрута в `/api/main`):
- **Аргументы**: `{enable?: bool, clear_node_bypass?: list[str], force_tick?: bool (по умолчанию true), urgent_sids?: list[str]}` (неверные типы -> `bad_args`).
- **Поведение**: при непустом `clear_node_bypass` снимает per-node флаг `tun_bypass` в `instances.json` (`app.clear_node_tun_bypass`); при `enable: true` и выключенном System TUN включает его (`system_tun_set`); вызывает `app.system_tun_retry()` (сбрасывает блокировку попыток старта TUN); сбрасывает cooldown переподключения узлов (`app.system_tun_force_rebind` - для всех при только что включённом TUN или пустом списке целей, иначе для объединения `urgent_sids` и очищенных `cleared_bypass`); при `force_tick: true` планирует немедленный `app._system_tun_tick()`.
- **Ответ**: `{ok: true, enabled: bool, retried: true, cleared_bypass: list[str], system_tun: system_tun_snapshot}`.

## Цепочки и Приложения: ключи settings.json вне /options (18-23.11.2026)
Эти ключи не входят в VALUES `/api/main/options` и в карточки вкладки Настройки: их пишет бэкенд окна Цепочек
(`backend/server.py`, live - через `server.B`, после записи REFRESH моду chains) или раздел мода Приложения
(`main_ui/mod_apps.py`). Включаются в ⚙ окна Цепочек (`components/Settings.tsx`), в ⚙ ряда модов (api_mods.md) и в ⚙
раздела Приложения (api_mod_apps.md).
| Ключ | Тип / по умолчанию | Эндпоинт | Смысл |
|---|---|---|---|
| parallel_nodes | bool / true (нет ключа) | `GET/PUT /api/settings/parallel_nodes` | «Резервный узел» (Р1) и общий выключатель резервов (RESERVE_CHAIN_CONTRACT.md) |
| reserve2 | `{enabled: bool, default_all: bool}` / оба false | `GET/PUT /api/settings/reserve2` `{enabled}`; `PUT /api/reserve?n=2 {default_all}` | «Резервный узел 2» (`"@reserve2"`), служебная цепочка `reserve_node: 2`; итог «вкл» = `parallel_nodes` AND `reserve2.enabled`; в ⚙ стоит сразу после «Резервного узла» и недоступен, пока тот выключен (RESERVE2_DONOR_CONTRACT.md §1) |
| donor_nodes | bool / true (нет ключа; выключает только явный false) | `GET/PUT /api/settings/donor_nodes`, `GET /api/donors` | «Донор прокси вне очереди» - только Главному узлу и включённым Р1/Р2; от `parallel_nodes` не зависит (RESERVE2_DONOR_CONTRACT.md §2) |
| main_reserve_shared_vless | bool / true (нет ключа; выключает только явный false) | `GET/PUT /api/settings/main_reserve_shared_vless` | «Общие VLESS-прокси Главного и Резервного» - совместное занятие VLESS Главным и Р1/Р2, постепенное схождение после подтверждённого e2e и сигналы устойчивости резервов донорам и сабцепочкам (SHARED_VLESS_MAIN_RESERVE_CONTRACT.md) |
| apps_chain_clone | bool / false (только настоящий true) | `GET/PUT /api/main/mod/apps/chain_clone` | Приложения: выбор обычной цепочки даёт приложению личную копию со своим портом; в ⚙ раздела - инверсией «Подключать к цепочке без дубля» (api_mod_apps.md) |
| chains_speed_preset | str / "max" (нет ключа или неизвестное значение - "max") | `GET/PUT /api/settings/chains_speed` `{preset}`; `POST /api/settings/chains_speed/apply` | Пресет скорости проверок цепочек max / fast / eco / min (19.11.2026; раздел ниже) |
Все `PUT`, кроме `chains_speed` (`{preset: id}`, неизвестный -> 422), принимают `{enabled: bool}` и отвечают `{enabled}`;
не bool -> 422. Формы ответов и mock - `webui_proto/API.md` («Reserve node chain», «Reserve node 2», «Out-of-queue
donor», «Shared VLESS for Main & Reserve nodes», «Speed presets») и api_mod_apps.md.

## Цепочки: пресеты скорости проверок (19.11.2026)
Слайдер «Скорость проверок» в ⚙ окна Цепочек. Источник правды - таблица `_TABLE` в `vless2socks/chain_speed.py`
(под слайдером - `summary()`); ответ `GET /api/settings/chains_speed`: `{preset, default:"max", presets, pending_restart,
stale}`.
| id | Название | Проба активного пути, с | Резервы, с | observatory | front burstObservatory | Шаг Watcher, с | CPU, % всех ядер |
|---|---|---|---|---|---|---|---|
| max | Максимальная | 10 | 10 | 5s | 10s | 20 | 5-22 |
| fast | Быстрая | 20 | 30 | 5s | 10s | 20 | 4-20 |
| eco | Экономная | 30 | 150 | 10s | 20s | 30 | 3-18 |
| min | Минимальная | 60 | 600 | 30s | 30s | 60 | 2-16 |
- 19.11.2026: observatory у max 5s (было 2s), окно исключения молчащего участника уровня «Резервный узел» -
  observatory + таймаут 5 с = 10 с (было 7). CPU - оценки по замеру 19.11.2026 (живая система, ~20 единиц), нижняя
  граница - спокойная сеть, верхняя - нестабильная; от стабильности сети зависят сильнее, чем от пресета. Подробные
  замеры - `webui_proto/docs/CPU_PROFILE.md`.
- max и fast совпадают по observatory (5s) и front (10s): переход между ними цепочки устаревшими не делает, разница -
  только частота проб.
- Применение: пробы активного пути / резервов и шаг Watcher читаются на лету (кэш `chain_speed.CACHE_S` 2 с).
  Интервалы observatory / front попадают в конфиг xray только при старте цепочки; работающие с другим интервалом -
  `stale` / `pending_restart`; «Применить сейчас» (`POST /api/settings/chains_speed/apply`) перезапускает их,
  соединения этих цепочек рвутся на несколько секунд.
- `chain_speed` не читается -> запасные значения `chain_runtime.PAR_PROBE_INTERVAL` "5s" и
  `chain_front.PAR_PROBE_INTERVAL` "10s" (= max).
- Решение по front: интервалы burstObservatory не менять (замер: ~0.13 % на front при 10s, ~0.06 % при 20/30s).
- Выход процесса, refused, смена сети / пробуждение замечаются сразу в любом пресете - пресет меняет только скорость
  обнаружения МОЛЧАЩЕГО отказа.
