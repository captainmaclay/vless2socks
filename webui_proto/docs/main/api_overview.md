# API вкладки «Обзор» (/api/main/...)

Код: бэкенд `backend/main_ui/overview.py`, хост `host_web/overview.py` (live), песочница `backend/main_ui/sandbox/overview.py`,
фронт `frontend/src/main/overview/*`, e2e `e2e/tests/main.overview.spec.ts`, unittest `tests/test_host_web_overview.py`.
Требования - req_overview.md. Ошибки как в SPEC: 404 not_found, 422 bad_args, 409 прочие отказы (`taken` и т.п.), 501 старый хост,
503 хост не отвечает; тело `{detail}` (+ `code`). Ответы песочницы с `mock: true`. Секретов (ссылок, ключей) в ответах нет.

Вид веба (режим, фильтр, «включённые сверху», открытые вкладки групп) - свой ключ settings.json `webui_main.overview`
(Tk-вид не трогается); `sort_default` - общий с Tk (ordering.SORT_DEFAULT_KEY). Строки (`rows`) строит хост теми же
моделями, что Tk (`_card_model`, `_header_model`, `_apps_section_rows`, `_topology_row`, `_node_card_part`).

## Состояние, вид, вкладки
| Метод | Путь | Тело / query | Ответ (op хоста) |
|---|---|---|---|
| GET | /overview/state | `?reveal_host_ip=1` - реальный IP хоста в топологии (иначе маска) | `STATE` (op `overview.state`) |
| PUT | /overview/view | `{mode?: "list"\|"groups"\|"group:<id>", filter_ref?: ""\|"type:<p>"\|"group:<id>"\|"set:<id>", by_type?, sort_default?, running_first?}` | `{view}` (`overview.view`); 422 неизвестный вид |
| POST | /overview/tabs | `{open:[gid]}` | `{view, tabs}`; последняя открытая становится активной (`overview.tabs`) |
| PUT | /overview/tabs | `{order:[gid]}` | `{view, tabs}` |
| DELETE | /overview/tabs/{gid} | | `{view, tabs}`; закрыта активная -> вид «По группам» |
| GET | /overview/tab_picker | | `{system:[ROW], types:[ROW], groups:[ROW]}`, ROW = `{id,title,icon,count,open}` |

`STATE` = `{view:{mode, filter:{ref,by_type}, running_first, tabs, sort_default, filter_target:{kind,key,name,icon}|null,
filter_count, sp_pin_top}, tabs:[{id,title,icon,system}], groups:[{id,name,count}], filter_options:[{section:"all"|"type"|"group"|"set",
ref,icon,name,count}], rows:[ROW], visible:[sid] (прокси открытого вида - для «Выделить все»), watcher:WATCHER,
counts:{total,running}, scope:{id,name}|null (WorkSpace), workspaces:[{id,name}], classic_onbridge:n, rev}`.

`rows` по порядку отрисовки, `kind`:
- `topology` `{stages:[{title,value,color}], note, eye, eye_open}`;
- `header` `{key, section, icon, name, count_text, count, renamable, system, fixed_order, menu:"group"|"apps"|null, members:[sid],
  actions, system_running:[name]}` (`system_running` непусто -> ■ группы спрашивает подтверждение);
- `hint` `{text, italic, big}`;
- `card` `{sid, section, port, dot:"up"|"starting"|"unhealthy"|"down", order, order_text, name, ports, geo, geo_color, ip, ip_today,
  globe:"green"|"gray"|"red", globe_state:"idle"|"checking"|"fail", bridge:color|null, bridge_text, bridge_click:CLICK|null,
  badges:[{text,color,kind:"ks"|"work"|"tg"|"ar"|"chain"|"bridge"|"onbridge"|"reserve"|"group"|"mod-<i>",click?:CLICK}],
  toggle:{label,state:"start"|"stop"|"busy"}, running, transitioning, reserved:"<причина>"|"", system_proxy}`;
  CLICK = `{kind:"onbridge"|"setup", sid}` | `{kind:"chain", chain}`. Один прокси может быть в нескольких секциях (группы, приложения).
- `mod_header` `{mod, key, section:"mod:<id>", icon, name, count_text, live, enabled, start, button:MODBTN|null,
  bulk:[{name,text,min_selected,enabled}], reorder}`; `mod_card` `{mod, key, section, dot, order_text, order_action, name,
  rename_action, ports, geo, geo_color, ip, node_sid, globe, globe_state, bridge, bridge_text, badges:[{text,color,kind,action,
  edit:{value,validate}|null}], buttons:[MODBTN], select, context}`; MODBTN = `{name,text,short,accent,enabled}`.
Цвета - имена палитры Tk: green / yellow / red / blue / teal / peach / purple / muted / text.

## Узлы Обзора
Одиночные старт/стоп/удаление - общие `/api/main/nodes/{sid}/start|stop`, `POST /api/main/nodes/delete` (API_MAIN.md).

| Метод | Путь | Тело | Ответ (op) |
|---|---|---|---|
| POST | /overview/nodes/start | `{all:true}` или `{sids}` | `{queued, reserved:[{sid,name,reason}]}` (`overview.start`; throttled, без зарезервированных цепочкой) |
| POST | /overview/nodes/stop | `{all:true}` или `{sids}` | `{stopped}` (`overview.stop`). Подтверждение «Остановить все» - на клиенте |
| POST | /overview/nodes/set | `{sids, set:SET}` | `{changed:[sid], refused:[{sid,field,reason}], added, already}` (`overview.set`) |
| PATCH | /overview/nodes/{sid} | `SET` | то же для одного |
| POST | /overview/nodes/onbridge | `{sids, on}` | `{changed:[sid], errors:[{sid,name,reason}]}` (служебные цепочки On-Bridge) |
| GET | /overview/onbridge/migrate | | план `{dry_run:true, plan:[{sid,bridge,chain}], names:{sid:name}, skip, backup:"", classic}` |
| POST | /overview/onbridge/migrate | | `{dry_run:false, plan, done:[sid], skip, errors, backup, names, classic}` |
| POST | /overview/nodes/check_ip | `{sids, bridge?}` | `{checked, skipped}` (остановленные пропускаются) |
| POST | /overview/geo/refresh_all | | `{count}` (прокси текущего WorkSpace) |
| POST | /overview/nodes/{sid}/globe | | `{started}` (false - проверка уже идёт); итог - в `card.globe_state/globe` по `overview.changed` |
| POST | /overview/nodes/{sid}/chrome | | `{started}` |
| POST | /overview/nodes/reorder | `{keys:[sid]}` - новый порядок секции | `{sort_default:false}` (выключает ⇅, учитывает «включённые сверху») |
| GET | /overview/nodes/{sid}/menu | | `{sid,name,killswitch, tun_bypass, onbridge:{on,disabled,why}, shows_bridge, classic_migrate_n, flags:[{id,icon,name,on}], lock_reason, groups:[{id,name,member}], workspaces:[{id,name,member}], apps:[{app_sys,title,position}], mod_items:[{mod,text,idx}]}` |
| GET | /overview/nodes/{sid}/names | | `{lines:[{label,value}], hint}` (меню «…») |
| POST | /overview/nodes/{sid}/mod_menu/{idx} | | `{sent}` - пункт меню мода (ACTION моду с `[port, 0, 0]`) |
| POST | /overview/nodes/delete_preview | `{sids}` | `{items:[BRIEF], locked:[BRIEF+reason], reserved:[BRIEF+reason], last, ws:{id,name}|null}`; BRIEF = `{sid,name,port}` |
| POST | /overview/nodes/ws_remove | `{sids}` | `{removed, ws}` - «Убрать из WorkSpace» (текущего) |

SET = `{name?, order? (число >=0, "," -> "."), killswitch?, tun_bypass? ("Напрямую, мимо TUN": instances.json `tun_bypass`, 16.11.2026; карточка - поле `tun_bypass`, ↗), system_proxy?, telegram_proxy?, work_proxy?, bridge?,
group?:{id, member}, add_group?:gid, clear_groups?:true, workspace?:{id, member}}`. Снятие SystemProxy у закреплённого модом -
в `refused` (не ошибка). Неверный `order` - 422 с текстом Tk.

## Группы
| Метод | Путь | Тело / query | Ответ |
|---|---|---|---|
| GET | /groups | | `{groups:[{id,name,count}], suggest:"Группа N"}` |
| POST | /groups | `{name, add_sids?}` | `{group:{id,name}, added}`; 422 пустое имя, 409 `taken` «Группа «X» уже существует.» |
| PATCH | /groups/{gid} | `{name}` | `{group}`; те же ошибки, 404 нет группы |
| GET | /groups/{gid}/delete_preview | | `{group, members, exclusive:[BRIEF], shared:[BRIEF]}` |
| DELETE | /groups/{gid} | `?mode=only\|with_proxies` | `{deleted_proxies:[sid], left:[sid]}` (with_proxies удаляет только эксклюзивные; общие лишь покидают группу) |
| POST | /groups/{gid}/workspace | `{ws_id, member}` | `{changed}` |

## WorkSpace из меню Обзора
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /overview/workspaces | | `{workspaces:[{id,name,groups}], current}` |
| POST | /overview/workspaces | `{add_sids?, add_group?}` | `{workspace:{id,name}}` («+ Новый WorkSpace с этим») |
| POST | /overview/workspaces/{ws_id}/proxies | `{sids, member}` | `{changed}` |
Выбор/переименование/удаление WorkSpace - шапка окна (агент settings).

## Watcher
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /watcher | | `WATCHER` |
| POST | /watcher | `{enabled}` | `WATCHER` |
| POST | /watcher/targets | `{key:"all"\|"group:<id>"}` | `WATCHER` (группа снимает «Все»; при Авто-ротации - выключает её и возвращает выбор с этой строкой) |
| POST | /watcher/auto_rotation | `{on}` | `WATCHER + {outside, pool}`; `outside > 0` - клиент спрашивает «Остановить N прокси вне пула Авто-ротации?» |
| POST | /watcher/stop_outside | | `{stopping}` |

WATCHER = `{enabled, targets:[key], pills:[{key,label,up,total,state:"ok"|"partial"|"down"|"none",icon}],
auto_rotation:{enabled,vless,awg,desc}, menu:{all:TARGET, groups:[TARGET], always, hint, inactive}}`, TARGET = `{key,id?,label,count,checked}`.

## Прочее
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /overview/telegram_link | | `{url}` (tg://socks общего порта Telegram; не секрет, но не логировать) |
| GET | /overview/apps | | `{apps:[{sys,instance,app,n,subs:[{proto,n}]}], installed}` (меню «Приложения») |
| POST | /overview/mods/{mod}/action | `{ref, card?, text?, keys?}` | `{sent}` или `{host:{cmd,args,sid?,ip?}}` (kind "host": веб сам делает `node.show`/`node.bridge_setup` -> вкладка Прокси, `node.copy_ip` -> буфер) |
| POST | /overview/mods/{mod}/start | | `{started}` («▶ Запустить» у stale-секции) |
`ref`: `button:<name>` / `badge:<i>` / `edit:<i>` (+`text`, `validate:"ip"` -> 422 «Неверный IP-адрес») / `order` / `rename` /
`context` (ACTION с `[0, 0]`) / `section_button` / `bulk:<name>` (+`keys`) / `reorder` (+`keys`).

## SSE (/api/main/events)
- `overview.changed` `{rev}` - что-то, что показывает Обзор, изменилось (хост: `overview.rev` раз в 1 с - отпечаток узлов, групп,
  settings.json, модов, глобусов, Watcher); клиент перезапрашивает `/overview/state`.
- общие: `nodes.states` `{states:[{sid,running,healthy,transitioning,ip,flag,country}]}` - клиент правит точки/кнопки карточек на месте;
  `nodes.changed` - перезапрос; `host {up}`.

## Операции хоста (`WEB`)
`overview.state|rev|view|tabs|tab_picker|start|stop|set|onbridge|migrate|check_ip|refresh_geo|globe|chrome|reorder|menu|names|
mod_menu|apps|delete_preview|ws_remove|ws_list|ws_set_proxies|ws_set_group|ws_create|tg_link|mod_action|mod_start`,
`groups.list|create|rename|delete_preview|delete`, `watcher.state|set|target|auto_rotation|stop_outside`. Все на Tk-потоке
(кроме `overview.tg_link`), danger-операций нет (подтверждения - на клиенте).

## Ограничения
- Пункты меню модов и ПКМ по карточке мода уходят моду с координатами `0, 0` (у веба нет экранных координат Tk) - меню мода
  откроется в углу/по умолчанию.
- Виртуализации списка нет (сотни карточек рисуются целиком).
- Каскадные подменю Tk (WorkSpace, Приложения) в вебе - плоские разделы меню.
- «Добавить подписку» ведёт на вкладку Прокси (`#/proxies/subscription`); диалоги Bridge/On-Bridge - страница узла на вкладке Прокси.
