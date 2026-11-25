## Моды
(агент mods, фаза C, 14.11.2026; требования - req_mods.md, решения - SPEC.md 2.5)

Вкладка: чипы включённых модов (порядок `mods_tab_order`, перетаскивание или Alt+←/→), клик = страница мода
(`#/mods/<id>`) с кнопкой "Открыть окно" (= клик по вкладке в Tk); `#/mods/chains[/<cid>]` - встроенное окно
Цепочек (src/App.tsx с `embedded`: без "⌂ vless2socks" и темы; своё API `/api/state`, SSE `/api/events` только пока
раздел открыт). Перезапуска и вкл/выкл модов нет - только статус (работает / не запущен / ждёт обновления / выключен).

### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /mods?probe=true | | `{mods:[MOD], order:[id], folder, lang, rev, host_up}` (op `mods.list`) |
| PUT | /mods/order | `{order:[id]}` | `{order}` - пишет `mods_tab_order` = `["mod:<id>",...]` (+ не названные в конце), Tk-ряд переставляется сразу; 422 неизвестный id |
| POST | /mods/{id}/open | `{focus?}` | `{started:true, id}` - как клик в Tk (`app.open_mod`); с focus у apps/chains - `open_apps_mod`/`open_chains_mod` (FOCUS с повтором). 404 не установлен, 409 `disabled` |
| PUT | /mods/{id}/autostart | `{on:bool}` | `{key, value}` - settings[`autostart_setting`]; Tk-чекбокс обновляется. 404 у мода нет автозапуска |
| GET | /mods/{id}/status | | `{id, running, code_stale, version_stamp, code_stamp, cards_live, tags_live}` (op `mods.state` ids=[id]) |
| POST | /mods/{id}/action | `{action:{kind,id\|cmd,args}, card?, text?, validate?:"ip", keys?, section?, pointer?:[x,y]}` | kind mod: `{delivered:"queued"\|"disabled"}` (ACTION в фоне хоста через `app._mod_send_action` -> `_mod_deliver`: PING, ensure_running, одна отправка; итог - лог/трей хоста). validate ip с плохим текстом -> 422 "Это не IP-адрес.". kind host: `view.section` -> `{navigate:{tab:"overview", section}}`, `node.show` -> `{navigate:{tab:"proxies", sid, port}}`, `node.bridge_setup` -> то же + `dialog:"bridge_setup"`, `node.copy_ip` -> `{ip, sid}` (копирует фронт) |
| GET | /mods/apps/memberships?sid= | | `{sid, memberships:[{app_sys, title, position, instance, app, proto, sub_sys}]}`; без sid - `{by_sid:{sid:[...]}}` |
| GET | /mods/apps/summary | | `{apps:[{instance, app, sys, n, subs:[{proto, proto_title, n}]}]}` |
| GET | /mods/sections?key= | | `{sections:[{mod, live, saved_at, enabled, section, rev}]}` - `gui._mod_sections` (живой пуш, иначе кэш) для Обзора |
| POST | /mods/chains/show | `{focus?}` | `{ok, shells:n}` - SSE `navigate {tab:"mods", sub:["chains", cid?]}` во все открытые оболочки (req_mods 9.5); n=0 - оболочки нет |
| POST | /mods/profiles/window | - | `{started, id}` (песочница `+mock:true`) - Пульт профилей в отдельном окне `app_window --app profiles` (op `mods.window` -> `app.open_mod_window`: окно + мод в фоне), api_mod_profiles.md. 404 / 409 `disabled` |
| POST | /mods/_sandbox | `{id, running?, code_stale?, cards_live?, enabled?}` | только песочница (e2e/демо); live -> 409 |

MOD = `{id, icon, title, about, name:{ru,en}, description:{ru,en}, version, api, control_port, service,
carries_traffic, enabled, autostart:{key,value}|null, running:bool|null, code_stale:bool|null, version_stamp,
code_stamp, cards:{live, saved_at, section_key}|null, tags_live, web}`. `running` null - нет порта управления.
`enabled` - мод в ряду хоста (`app._mods`, набор читается при старте хоста, как в Tk). `web` - встроенный раздел (chains).

### ⚙ ряда модов: блок «Цепочки» (18-23.11.2026)
⚙ в конце ряда модов (`mods-menu-btn` -> поповер `mods-menu`, src/main/mods/index.tsx `ModsMenu`): «Автозапуск
остановленных модов (watcher)» (`mods-watchdog`, `GET/PUT /api/main/mods/watchdog`, settings `mods_watchdog`) и блок
`mods-chains-block` - те же выключатели, что ⚙ окна Цепочек, через API Цепочек (`/api/settings/...`, не `/api/main`),
читаются при открытии поповера:
| testid | Что | Ключ settings / API |
|---|---|---|
| `mods-systun` | Главный узел | `system_tun.enabled`, `PUT /api/settings/system_tun` |
| `mods-rsv-row` / `mods-rsv` (+ `mods-rsv-open`, `mods-rsv-hint`) | Резервный узел (Р1), общий выключатель резервов | `parallel_nodes`, `PUT /api/settings/parallel_nodes` |
| `mods-rsv2-row` (`data-on`) / `mods-rsv2` (+ `mods-rsv2-open`, `mods-rsv2-hint`) | Резервный узел 2 - сразу под Р1; при выкл Р1 disabled, подсказка `rc2_need_main` | `reserve2.enabled`, `PUT /api/settings/reserve2` |
| `mods-donor-row` (`data-on`) / `mods-donor` (+ `mods-donor-hint`) | Донор прокси вне очереди | `donor_nodes` (нет ключа = true), `PUT /api/settings/donor_nodes` |
| `mods-shared-vless-row` (`data-on`) / `mods-shared-vless` (+ `mods-shared-vless-hint`) | Общие VLESS-прокси Главного и Резервного | `main_reserve_shared_vless` (нет ключа = true), `PUT /api/settings/main_reserve_shared_vless` |

Р2, донор и общие VLESS читаются каждый отдельно: старый бэкенд без них оставляет остальной блок рабочим (строка = null).
Смысл настроек - `docs/RESERVE_CHAIN_CONTRACT.md`, `docs/RESERVE2_DONOR_CONTRACT.md` и
`docs/SHARED_VLESS_MAIN_RESERVE_CONTRACT.md`, API - `webui_proto/API.md` («Reserve node chain», «Reserve node 2»,
«Out-of-queue donor», «Shared VLESS for Main & Reserve nodes»), testid - frontend/TESTIDS.md.

### Операции хоста WEB (host_web/mods.py)
| op | tk | args | ответ |
|---|---|---|---|
| mods.list | нет (PING/VERSION в IPC-потоке, параллельно, таймаут 0.5 с) | `{probe?, lang?}` | см. GET /mods |
| mods.state | нет | `{ids?}` | `{mods:[{id, running, code_stale, version_stamp, code_stamp, cards_live, tags_live}], rev}` |
| mods.open | да | `{id, focus?}` | `{started, id}`; коды `not_found`, `disabled`, `bad_args` |
| mods.set_order | да | `{order:[id]}` | `{order}` |
| mods.set_autostart | да | `{id, on}` | `{key, value}` |
| mods.action | да | см. POST action | см. POST action |
| mods.apps_memberships | нет | `{sid?}` | см. выше |
| mods.apps_summary | нет | | см. выше |
| mods.sections | нет | `{key?}` | см. выше |
Не danger: ничего не удаляется; запись settings - через `settings_manager.set_setting` в хосте.
`rev` - отпечаток порядка / включённых / значений автозапуска (смена извне -> SSE `mods.changed`).
Песочница (main_ui/sandbox/mods.py): те же имена и формы; три демо-мода (тексты из manifest), apps-демо на узлах
Proxy-1/2/4, демо-секция profiles; "open" только помечает мод запущенным в памяти. + `mods.sandbox_set`.

### SSE (/api/main/events)
- `mods` `{mods:[{id, running, code_stale, cards_live, tags_live}]}` - опрос `mods.state` раз в 3 с, при изменении
  (первый опрос процесса - весь список).
- `mods.changed` `{reason:"settings"}` - сменился `rev` (порядок / автозапуск / включённые, в т.ч. из Tk).
- `navigate` `{tab, sub}` - от POST /mods/chains/show; вкладка Моды слушает сама, оболочке нужно слушать всегда (см.
  отчёт: правка MainApp).

### Фронт (src/main/mods/)
`index.tsx` (чипы `mods-tabs`, `mods-tab-<id>`, `mods-disabled`, `mods-empty`, `mods-folder`), `ModPage.tsx`
(`mod-page-<id>`, `mod-title`, `mod-about`, `mod-version`, `mod-status-<id>` с `data-status` running|stopped|stale|
disabled|unknown, `mod-open-<id>`, `mod-autostart-<id>`), `ChainsSection.tsx` (`mods-section-chains`), `api.ts` -
общие для других вкладок: `useMods`, `openMod(id, title?, focus?)`, `openChain(cid?)` (навигация в раздел),
`runCardAction(mod, body)`, `appsMemberships(sid)`.
