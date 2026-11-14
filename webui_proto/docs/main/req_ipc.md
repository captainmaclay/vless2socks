# req_ipc - реестр IPC-команд хоста vless2socks (127.0.0.1:10199)

Общий раздел для всех групп фазы A. Только разбор кода (14.11.2026), ничего не отправлялось на 10199.
Сервер: `vless2socks/ipc_server.py` (`SingleInstanceIpcServer`), обработчики - `gui.py` (`VlessApp`), часть - `mod_host.py`.

## 1. Протокол

| Что | Значение | Код |
|---|---|---|
| Транспорт | TCP 127.0.0.1, порт `DEFAULT_IPC_PORT` = env `V2S_IPC_PORT` или 10199 (плохое значение env -> ValueError, без отката на 10199) | ipc_server.py:21-40 |
| Запрос | одна строка UTF-8 до `\n`, максимум `MAX_LINE_BYTES` = 256 KB + 1 KB (длиннее - обрезается, JSON не разберётся) | ipc_server.py:73, 173-185 |
| Ответ | одна строка + `\n`, соединение закрывается | ipc_server.py:211, 219, 246 |
| Таймауты | чтение запроса 2 с (`READ_TIMEOUT_S`), запись ответа 35 с (`REPLY_TIMEOUT_S`) | ipc_server.py:70-71, 190-194 |
| Аутентификация | НЕТ: любой локальный процесс | |
| Поток | `accept` в `IpcServerThread`, на каждое соединение свой daemon-поток | ipc_server.py:163-170 |
| Разбор | `name = первое слово .upper()`, `args = остальное split()` (регистр аргументов сохраняется); для `REST_OF_LINE` последний аргумент - остаток строки с пробелами: MOD_CARDS 2, MOD_NODE_TAGS 2, NODE_RESERVE 3 | ipc_server.py:196-200, 65 |
| Диспетчер | 1) `name in COMMANDS_WITH_ARGS` -> `on_command(name,args)` (= `_ipc_on_command` gui.py:13844), исключение -> `{"ok": false, "error": "internal error"}`, нет обработчика -> `"not supported"`; 2) ВСЯ строка `.upper() == "SHOW"` / `"RESTART"` / in (`REFRESH`,`UPDATE_CLAUDE`,`UPDATE_VENDOR_C`) / `"PING"`; 3) иначе `on_other(name, raw line)` (= `_ipc_on_other` gui.py:8868), `None` -> `UNKNOWN` | ipc_server.py:201-246 |
| Лог | "Received IPC command: X", кроме `QUIET_COMMANDS` (MOD_CARDS, MOD_NODE_TAGS, NODE_LIST, NODE_CONF - частые/с секретами) | ipc_server.py:67, 202 |
| Клиенты | `send_ipc_command` читает только первые 1024 байта (для OK/PONG); `send_ipc_request` - до `\n` (для JSON) | ipc_server.py:76-103 |
| Tk-поток | `_ipc_on_gui(fn)`: `after(0, fn)` (потокобезопасный `after` gui.py:13531 -> очередь `_drain_ui_queue` 20 мс) и ожидание до `IPC_GUI_WAIT_S` = 15 с; не дождался -> `{"ok": false, "error": "gui busy"}`, НО работа всё равно выполнится позже | gui.py:8727-8743, 8177 |
| Зарезервировано хостом | `mod_host.HOST_IPC_COMMANDS` - мод не может перехватить эти имена | mod_host.py:45-50 |

Особенности разбора: `SHOW x` / `REFRESH now` (с аргументами) - не совпадают целиком и уходят в `on_other` -> `UNKNOWN`.
Пустая строка - соединение закрывается без ответа.

## 2. Команды хоста

Колонка "Поток": IPC = в потоке соединения; Tk = через `_ipc_on_gui` (ждёт до 15 с); Tk-async = `after(0)` без
ожидания, ответ сразу. Формат JSON-ответа: `{"ok": bool, ...}`; ошибка `{"ok": false, "error": "<текст>"}`.

### 2.1 Простые (без аргументов)
| Команда | Ответ | Поток | Действие / побочные эффекты | Кто шлёт | Код |
|---|---|---|---|---|---|
| `PING` | `PONG` | IPC | ничего | проверки живости | ipc_server.py:236 |
| `SHOW` | `OK` (всегда, даже при ошибке) | Tk-async | `_do_show`: deiconify, SW_RESTORE, SetForegroundWindow, lift, topmost on/off, focus_force - **крадёт фокус** | второй запуск gui (`request_show_running_instance`, gui.py:14529), кнопки "главное окно" в модах (`show_main_gui`) | ipc_server.py:212, gui.py:13825, 14009 |
| `RESTART` | `OK` | Tk-async | `restart_all`: горячий рестарт всех работающих прокси (остановленные не трогает), с троттлингом; лог "🔄 [IPC] RESTART" | внешние скрипты | ipc_server.py:220, gui.py:13831, 13090 |
| `REFRESH`, `UPDATE_CLAUDE`, `UPDATE_VENDOR_C` | `OK` | Tk-async | `_refresh_views`: стиль ⇅, refresh_overview, REFRESH живым модам (debounce 300 мс), route lock узлов. Прокси не перезапускаются | chains_model.notify (webui, моды), моды, скрипты Vendor C | ipc_server.py:228, gui.py:13837, 8667 |

### 2.2 Моды (MODS_CONTRACT.md)
| Команда | Аргументы | Ответ | Поток | Действие | Код |
|---|---|---|---|---|---|
| `MOD_HELLO <id> <api>` | api - int | `{ok:true, host_api:2, app_version}`; api > 2 -> `{ok:false, error:"api too new", host_api:2}`; нет/не int -> `bad arguments` | IPC | только чтение | gui.py:13847, mod_host.py:482-497, MOD_API_VERSION mod_host.py:34 |
| `MOD_LIST` | - | `{ok:true, mods:[{id, version, api, enabled}]}` | IPC | discover манифестов + settings | mod_host.py:498-501 |
| `MOD_CARDS <id> <json>` | json - остаток строки, ≤256 KB | `{ok:true}` / `{ok:false, error:"bad arguments"|"mod not installed"|<ошибка разбора>}` | IPC (разбор и запись в store), перерисовка Обзора в Tk | `mod_cards.parse`, `CardsStore.put`; изменилось -> refresh_overview; запуск mod-watch; отказ логируется один раз на причину. QUIET | gui.py:8323-8342, 8314 |
| `MOD_NODE_TAGS <id> <json>` | как выше | как выше | IPC + Tk-async | `mod_nodes.parse`, `NodeTagsStore.put`; изменилось -> refresh_overview + refresh_route_lock всех узлов (защита/блокировка узлов модом). QUIET | gui.py:8285-8312 |

### 2.3 Узлы (node API)
Узел по порту = `_node_by_port(port)` (gui.py:7339), по сервисному имени = `cfg["sid"]` ("Proxy-N"), строго один
(иначе `no such node` / `sid is not unique`).

| Команда | Аргументы | Ответ | Поток | Действие / побочные эффекты | Кто шлёт | Код |
|---|---|---|---|---|---|---|
| `NODE_LIST` | - | `{ok:true, nodes:[NODE]}` | Tk | только чтение. QUIET | моды apps, chains, profiles; webui backend | gui.py:8786, 8745 |
| `NODE_CHECK_IP <port> [bridge]` | port int; второй арг. только `bridge` (регистр любой) | `{ok:true}` / `bad arguments` / `no such node` (+port) / `node stopped` / `node is not On-Bridge` | Tk | `_check_ip_many([node], with_bridge)` - проверка выходного IP (сеть через прокси), обновление карточки/ip_history | profiles (SP_CHECK_IP) | gui.py:8798-8822 |
| `NODE_SHOW <port>` | port | `{ok:true}` | Tk | показать главное окно (фокус) + вкладка узла в "Прокси" (`_jump_to_instance`) | apps, profiles | gui.py:8823-8826, 8571 |
| `NODE_BRIDGE_SETUP <port>` | port | `{ok:true}` | Tk | показать окно + диалог BridgeSetupDialog | profiles | gui.py:8827-8830, 7582 |
| `NODE_START <port>` | port | `{ok:true, running}`; зарезервированный цепочкой -> `{ok:false, error:<причина>, port}` | Tk | `start_async` если не running и не transitioning (xray/процесс) | apps, chains, profiles | gui.py:8831-8836 |
| `NODE_STOP <port>` | port | `{ok:true, running}` | Tk | `stop_async` (разрешён и для защищённых узлов) | chains, profiles, webui | gui.py:8837-8839 |
| `NODE_RESTART <port>` | port | `{ok:true, running}` / отказ резерва | Tk | `restart_async` если не transitioning | apps, chains, profiles | gui.py:8840-8842 |
| `NODE_CONF <Proxy-n>` | sid | `{ok:true, sid, name, proto, url}` / `{ok:false, error, sid}` | Tk | только чтение; **url содержит секреты** (QUIET, не логировать) | chains (звенья 2..N), webui | gui.py:8792-8795, 8839-8849 |
| `NODE_SET_ON_BRIDGE <Proxy-n> <0|1>` | sid, 0/1 | `{ok:true, sid, port, on_bridge, chain, running, restarting:false}` / `bad arguments` / `node is a bridge` / `<onbridge_refusal>` (OpenVPN) / ошибка _onbridge_set_many | Tk | создать/удалить служебную цепочку On-Bridge узла (settings "chains"), REFRESH моду chains; хост ничего не перезапускает | profiles (карточка SystemProfile) | gui.py:13852-13855, 13943-13965 |
| `NODE_CHAIN_BRIDGE <Proxy-n> <chain-N> <port>` / `<Proxy-n> - 0` | sid, id цепочки, порт (`valid_chain_bridge`) | `{ok:true, sid, restarted}` / `bad arguments` / нет узла | Tk | узел ходит через bridge-порт цепочки (bridgeVia 127.0.0.1:port, strict) или снять; может перезапустить узел; instances.json | chains | gui.py:13858-13862, 13920-13928, разбор 4625 |
| `NODE_RESERVE <Proxy-n> <chain-N> [<имя цепочки>]` / `<Proxy-n> - 0` (также `- -`, `-`) | имя - остаток строки, ≤120 | `{ok:true, sid, stopped}` / `{ok:false, error:<ValueError>, sid}` | Tk | цепочка резервирует WG/AWG-узел: работающий останавливается, никто не может его стартовать до снятия; снятие сам узел не стартует | chains | gui.py:13863-13867, 13905-13918, разбор 4647 |
| `NODE_DELETE <Proxy-n> [<Proxy-n> ...]` | sid без пробелов, ≥1 | `{ok:true, deleted:[sid], refused:[{sid, reason}]}` / `{ok:false, error:"cannot delete the last proxy", refused}` / `bad arguments` | Tk | удалить прокси без диалога (`_remove_instances`: стоп, удаление, сохранение); отказ для неизвестных, защищённых (pinned модом) и зарезервированных; хотя бы один прокси остаётся | chains (копии AWG), webui | gui.py:13868-13872, 13876-13903 |
| `SERVICES_RESTART <wsl|work|system|telegram>` | ровно один | `{ok:true, started:true}` / `{ok:false, error:"restart in progress"}` / `bad arguments` | Tk (запуск), работа в фоне | `execute_restart_services(only=...)`: **HUD-окно поверх всех**, wsl -> перезапуск WSL (terminate/shutdown/wake), иначе рестарт всех узлов с флагом WorkProxy/SystemProxy/TelegramProxy + sync Telegram-диспетчера; по окончании EVENT services_restarted модам | profiles | gui.py:8788-8791, 8851-8855, 13373 |
| `ONBRIDGE_MIGRATE [--dry-run]` | только [] или ["--dry-run"] | dry: `{ok, dry_run:true, plan, backup:"", chain, skip}`; иначе `{ok, dry_run:false, plan, backup, done, skip, errors}` / `{ok:false, error:"backup failed: ..."}` / `bad arguments` | Tk (может длиться > 15 с -> `gui busy`, но выполняется) | без подтверждения: бэкап instances.json+settings.json, перенос классических On-Bridge на служебные цепочки, save_all, REFRESH мода chains | вручную / скрипты | gui.py:13856-13857, 8002-8014, 7954 |

**NODE** (`_node_dict` gui.py:8745-8778): `sid, port, listen, name, order, running, healthy, transitioning,
system_proxy, work_proxy, telegram_proxy, bridge, bridge_node, on_bridge, ip, country, flag, proto, server_key`
(хеш host:port сервера), `key_hash` (хеш ключа WG/AWG), `groups:[id], workspaces:[id], ip_shown, ip_at,
ip_confirmed, bridge?:{via, ip, at, port, name, confirmed, direct, summary}` (только On-Bridge),
`chain_bridge:{chain, port, name}|null, onbridge_chain:<id>|null, reserved:{chain, name}|null`. Ссылки/ключей нет.

### 2.4 Ретрансляция модам (`on_other`)
`_ipc_on_other(name, line)` (gui.py:8868): `mod_host.relay_table` (mod_host.py:332) - имя -> мод по манифесту
`ipc_commands` (имена хоста игнорируются, при конфликте побеждает первый по id); отправка `IPC <вся строка>` на
control-порт мода через `request_control` (mod_host.py:274, ждёт до 30 с, ответ ≤4 MB). Выполняется в IPC-потоке
(Tk свободен - мод может звать NODE_LIST). Мод не запущен / не ответил -> `None` -> `UNKNOWN` (хост мод НЕ запускает).
Таблица кэшируется в `_mod_relay`, сбрасывается при пересборке ряда модов (gui.py:6569).

Сейчас `ipc_commands` есть только у мода **profiles** (mods/profiles/manifest.json:16, порт 10198), обработчик
`Store.handle_ipc` (mods/profiles/store.py:345); у apps (10197) и chains (10196) - `[]`.

| Команда | Аргументы | Ответ | Действие | Код store.py |
|---|---|---|---|---|
| `GET_SYSTEM_PROFILES` | - | `{ok:true, profiles:[профиль + node:{name, running, healthy, ip, country, system_proxy, sid, ip_shown, ip_at, ip_confirmed, on_bridge, bridge}|null], error}` | чтение system_profiles.json + NODE_LIST | 352-353, 52-60 |
| `SP_SET_EMAIL <pid> <email>` | | `{ok:true, profile}` | запись system_profiles.json | 377 |
| `SP_PIN <pid> <port>` | | `{ok:true, profile, warning?}` (тот же сервер у узлов...) / `host_down` | закрепить профиль за узлом | 379-391 |
| `SP_UNPIN <pid>` | | `{ok:true, profile}` / `{ok:false, error:"set is running", processes}` | открепить (проверка процессов - WSL, медленно) | 356-359, 392 |
| `SP_SET_NAME <pid> <name urlencoded>` | | `{ok:true, profile}` | имя (unquote) | 394-395 |
| `SP_SET_ORDER <pid,pid,...>` | | `{ok:true}` | порядок | 396-397 |
| `SP_CHECK_IP <pid>` / `SP_CHECK_IP_BRIDGE <pid>` | | ответ NODE_CHECK_IP хоста / `no pinned node` / `vless2socks не запущен` | -> NODE_CHECK_IP <pinned_port> [bridge] | 354-355, 413-430 |
| `SP_DELETE <pid>` | | `{ok:true, id, state:"cleaning", backup_root}` / `set is running` | удаление (закреплённый - отказ), чистка хвостов в фоне | 398-411 |
Ошибки: `bad arguments`, `read-only: ...`, коды `SystemProfileError` (`{ok:false, error:<code>, detail}`).

## 3. Хост -> моды (control-порты модов, для полноты)
Порты из манифестов: chains 10196, apps 10197, profiles 10198 (переопределяются `V2S_MOD_PORT_<ID>`,
ipc_server.py:35). Отправка `mod_host.send_control` (ответ ≤256 байт, mod_host.py:261) или `request_control`.

| Строка | Когда | Код |
|---|---|---|
| `PING` -> `OK` | проверка живости, `ensure_running` (старт с `--background`, ждать 8 с) | mod_host.py:297 |
| `REFRESH` | `_mod_notify_refresh` (debounce 300 мс) живым модам; моду chains из `_onbridge_refresh_mod` | gui.py:8652, 7720 |
| `EVENT <name> <json>` | `backup_restored {}`, `services_restarted {which:[...]}` живым модам | gui.py:8648 |
| `ACTION {"card","id","args"}` | кнопки карточек модов (мод стартует при необходимости, строка не повторяется) | gui.py:8595-8630 |
| `IPC <line>` | ретрансляция (2.4) | gui.py:8877 |

## 4. Нужные новые команды хоста (минимальный набор для веб-вида основного окна)

Все - в `COMMANDS_WITH_ARGS` (+ `HOST_IPC_COMMANDS`), JSON-ответ `{ok,...}`, работа на Tk через `_ipc_on_gui`.
Команды с секретами - в `QUIET_COMMANDS`. Для опасных (отмечены ⚠) предлагается обязательный аргумент-подтверждение
`confirm=<токен>` (токен - из файла runtime/ipc_token, читаемого только локальным пользователем) - решение основного
агента (порт без авторизации).

| # | Команда | Аргументы | Ответ | Что делает (существующий код) | Для |
|---|---|---|---|---|---|
| 4.1 | `SETTINGS_APPLY <json>` (REST_OF_LINE 1) | `{key: value}` из белого списка: language, telegram_proxy_port, launch_at_startup, start_minimized_tray, restart_wsl/work_proxy/system_proxy/telegram_proxy, sp_pin_top, sp_chain_geo_block (без диалога), window_aspect_lock, wsl_watchdog_enabled, + "сразу"-ключи (force_port_takeover, reconnect_intervals, proxy_start_port, auto_rotation_*_count, auto_backup_enabled, backup_interval_hours, backup_dir) | `{ok, applied:{k:"now"|"host"|"restart"}, errors:{k:reason}, tg_port?:{state}}` | те же обработчики, что у виджетов: `_apply_language` 12759, `apply_telegram_port` 10798, `_set_launch_at_startup` 13686, `_set_start_minimized_tray` 13696, `set_restart_services_flags` + Tk vars, `_on_pin_top_toggled` 11447, гео-блок 7700 (ask=lambda: True), `_apply_aspect_lock` 9554, `wsl_watchdog.set_enabled` 13727; синхронизирует Tk-переменные открытых вкладок и меню трея | все вкладки (альтернатива минимальнее: `SETTINGS_RELOAD` - перечитать файл и синхронизировать) |
| 4.2 | `APP_STATE` | - | `{version, lang, hidden, counts:{total,running,healthy,scope}, workspace, update:{available,version,checking,downloading,pct,status}, services_busy, restart_flags, watchdog:get_state(), tray_supported, frozen}` | чтение: `_update_header_stats_now` 13150, `update_available` 12664, `_restart_services_busy`, `wsl_watchdog.get_state` | шапка, трей, SSE app |
| 4.3 | расширение `SERVICES_RESTART` | `checked` (по сохранённым флагам) или список `wsl,work` | как сейчас | `execute_restart_services()` без only / с набором | кнопка RestartServices |
| 4.4 | `LOG_TAIL <after_seq>` | seq | `{lines:[{seq,ts,text}], next}` | нужен кольцевой буфер в `_log` 13556 (например 500 строк, LOG_WIDGET_MAX_LINES) | журнал |
| 4.5 | `APP_HIDE`, ⚠`APP_EXIT` | - / confirm | `{ok}` | `_hide_to_tray` 13817 / `_exit` 14038 (стоп всех прокси) | шапка/трей |
| 4.6 | `BACKUP_EXPORT [<json {dir?, password?}>]` (QUIET) | без password - сохранённый | `{ok, path, last_backup_time}` | `save_all` + `export_encrypted_backup` (как `_export_backup` 12249 без диалогов) | Бэкап |
| 4.7 | ⚠`BACKUP_RESTORE <json {path, password?}>` (QUIET) | | `{ok, count}` / `{ok:false, error:"bad password"|...}` | `_restore_specific_backup` 12175 без messagebox (stop_all, reload, sync флагов, автозапуск, TG-порт, язык, EVENT backup_restored) | Бэкап |
| 4.8 | ⚠`FACTORY_RESET` | confirm | `{ok}` | `_danger_wipe_all` 12280 без диалога | Бэкап |
| 4.9 | `UPDATE_STATE`, `UPDATE_CHECK`, ⚠`UPDATE_START` | - / - / confirm | состояние / `{started}` / `{ok, frozen, page_url?}` | `_update_result`, `check_updates_now(manual)` 12634, `start_update` 12703 без askyesno (frozen: скачать, свап, выход) | Обновление |
| 4.10 | (опц.) `SAVE_ALL` | - | `{ok}` | `save_all` 13128 - если экспорт делает бэкенд | Бэкап |

Не нужны новые команды: WSL-изоляция (бэкенд вызывает wsl-proxy-isolation сам; активный порт - NODE_LIST),
список/пароль бэкапов (файлы), TG-ссылка (по settings), перенос On-Bridge (ONBRIDGE_MIGRATE есть), обновить
интерфейс (REFRESH), показать окно (SHOW).
