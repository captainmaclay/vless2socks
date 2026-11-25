# req_mods - вкладка "Моды" основного окна (фаза A)

Группа **mods**. Источник - код на 14.11.2026 (gui.py 14555 строк; номера строк ниже - по текущему файлу, они
сдвинулись от ориентиров WORKFLOW: `_create_mods_row` 6566, `_build_mod_page` 6682 и т.д.).
Файлы: gui.py, mod_host.py, mod_cards.py, mod_nodes.py, mod_update.py, app_list_page.py, MODS_CONTRACT.md,
mods/{apps,chains,profiles}/manifest.json + control_reply модов, vless2socks/ipc_server.py, webui_proto/backend.

Главный вывод разбора: **сама вкладка "Моды" в Tk очень тонкая** - второй ряд вкладок (по одной на включённый мод),
страница-заглушка мода (иконка, имя, описание, версия, "Открыть", у profiles - чекбокс автозапуска) и клик по вкладке =
открыть окно мода. Кнопок "перезапустить / включить / обновить" в основном окне **нет** (см. 2.6). Всё остальное,
что моды показывают в основном окне, живёт на других вкладках (Обзор, вкладка узла, меню карточки, трей) и приходит
через IPC-пуши модов (MOD_CARDS, MOD_NODE_TAGS) или через чтение apps_model/chains_model.

---

## 1. Карта UI

### 1.1 Вкладка верхнего ряда
```
nav_notebook
└─ "🎛 Моды" (nav_mods)                         gui.py:6461-6465 mods_frame
   └─ mods_notebook (второй ряд вкладок, place y=0, выезжает сверху)   gui.py:6463-6465, _slide_down_mods 6598
      ├─ "<icon> <title(lang)>" на каждый ВКЛЮЧЁННЫЙ мод (порядок: mods_tab_order, иначе по id)   6577-6581, _mod_tab_text 6591
      │   ├─ "⛓ Цепочки"     (mod:chains, control_port 10196)
      │   ├─ "📦 Приложения" (mod:apps,   control_port 10197)
      │   └─ "🧩 Профиль"    (mod:profiles, control_port 10198)
      │   страница мода (_build_mod_page 6682-6709), по центру (relx .5, rely .4):
      │   ├─ Label  "<icon> <title>"            16 bold
      │   ├─ Label  описание m.about(lang)      (только если есть), wraplength 520
      │   ├─ Label  "Версия {version}"          (mod_version) - версия из manifest, НЕ code stamp
      │   ├─ MacButton "Открыть"                (mod_open), variant secondary -> open_mod(id)
      │   └─ Checkbutton "Открывать вместе с программой" (mod_autostart) - только при manifest.autostart_setting
      │                                          (сейчас только profiles: profiles_console_autostart)
      └─ при 0 включённых модов: "🎛 Нет модов" (mods_none_tab)      6582-6584
          ├─ Label "🎛 Моды не установлены"     (mods_none) 14 bold
          └─ Label "Мод - это папка с manifest.json в: {folder}" (mods_none_hint, folder = mod_host.mods_dirs()[0])
```
i18n (ru): i18n.py:832-847 (`nav_mods`, `mod_start`, `mod_stale_hint`, `mod_disabled`, `mod_not_answering`,
`mod_autostart`, `tray_mods`, `mods_none`, `mods_none_tab`, `mods_none_hint`, `mod_open`, `mod_version`,
`mod_not_installed`); en: i18n.py:27-42. Заголовок/описание мода - из manifest `name`/`description` {ru,en}
(`ModManifest.title/about`, mod_host.py:72-77, выбор lang -> en -> ru -> id). `nav_profile` и
`profiles_console_title/hint/open` (i18n.py:833, 1177-1179) в gui.py больше не используются - мусор от старой вкладки.

### 1.2 Где ещё моды видны в основном окне (не во вкладке "Моды", но данные/действия - наши)
| Место | Что | Код |
|---|---|---|
| Обзор, секции модов | секция карточек, присланная модом (MOD_CARDS): заголовок с кнопкой, подсказки, карточки, bulk-кнопки панели выбора; сейчас только profiles -> секция `sys:profile` ("SystemProfile") | `_mod_section_rows` 8399, `_mod_rows` 8412, `_mod_card_model` 8461, `_sync_mod_bulk_buttons` 8707; вызов в refresh_overview 7084-7126 |
| Обзор, устаревшая секция | мод не пушил >45 с: секция из кэша + подсказка "{name} не запущен: данные на HH:MM" + кнопка "▶ Запустить" (mod_start) в заголовке; выключенный мод - подсказка "{name} выключен", без кнопки | `_mod_rows` 8416-8425 |
| Обзор, категория `sys:apps` "📦 Приложения" | подзаголовки по подгруппам приложений ("Приложение1 › Discord · VLESS", sys, автоподъём/без автоподъёма) и карточки их прокси | `_apps_section_rows` 10260 (apps_model.subgroups) |
| Меню карточки прокси -> "📦 Приложения ›" | по строке на членство (`ctx_apps_item` "{title} (#{position})"), "Не входит в приложения", разделитель, "Открыть «Приложения»" | `_apps_submenu_for_proxy` 10286, подключение 10429 |
| ПКМ по чипу/строке категории "Приложения" | меню: заголовок, "{instance} › {app} ({n})" и под ним "{proto}: {n}" по подгруппам, "Приложений пока нет", "Открыть «Приложения»" | `_apps_category_menu` 10302, `_apps_open_category_menu` 10325, бинд 5550 |
| Карточка/вкладка узла: метка мода | `label`/`badges`/`links` из MOD_NODE_TAGS (профили: "SystemProfile {6} · Profile-6: a@b.c", "SystemProxy · не привязан") | `_node_tags_for` 8243, `_node_tag_label` 8257 |
| Меню карточки узла: пункты мода | `menu` из MOD_NODE_TAGS после флагов ("🧩 Открыть профиль", "Открепить профиль", "🧩 Привязать к профилю…") | `_add_node_tag_menu` 8263, `_node_tag_action` 8274 |
| Блокировка маршрута узла | `protected` из MOD_NODE_TAGS -> причина замка ("Узел закреплён за SystemProfile …") | `_node_lock_reason` 8253, `_on_node_tags_changed` 8306 |
| Бейдж "⛓ On-Bridge · <цепочка>" на узле | клик -> своя служебная цепочка: OnBridgeDialog; чужая цепочка -> открыть мод Цепочки + FOCUS cid | `chain_bridge_badge` 4111, `_open_my_chain` 4120 |
| Бейдж "🔒 резерв цепочки <name>" | клик -> мод Цепочки + FOCUS cid | `reserve_badge` 4288, `_open_reserving_chain` 4293 |
| OnBridgeDialog "Расширенно…" | мод Цепочки + FOCUS cid | `_onbridge_open_dialog` 7917-7926 |
| Трей "🎛 Моды ›" | по пункту на включённый мод -> open_mod; пункт скрыт, если модов нет | `_build_tray_menu` 13612, `_tray_mod_items` 13748, `_tray_open_mod` 13754 |

Владельцы UI этих мест - группы overview / proxies / settings-misc; от группы mods - данные и действия
(раздел 5-6: `/api/main/mods/...`), чтобы все вкладки звали одно и то же.

### 1.3 Что открывает отдельные окна модов
Все пути сводятся к `mod_host.open_mod(m)` в фоне (+ опционально `FOCUS <arg>`):
`open_mod` 6711 (вкладка, "Открыть", трей, "▶ Запустить", автостарт), `open_apps_mod(app_sys)` 10333,
`open_chains_mod(chain_id)` 10365, `open_profiles_console` 6744 (= open_mod("profiles")).
**С 15.11.2026 (SPEC main, решение 15)** при settings `webui_default` (по умолчанию True) эти пути открывают веб-вид
основного окна на `mods/<id>[/<focus>]` (`host_web/launch.py open_main_webui(app, route)`), а мод только запускается в
фоне (`--background`). Исключение - Профиль: свое отдельное веб-окно `app_window --app profiles` (`/profiles`,
`open_mod_window`: окно + мод в фоне; так же автозапуск профилей и веб ⚙ `POST /mods/profiles/window`). Tk-окно мода - явно: op `mods.open` -> `app.show_mod_tk`
(`SHOW_TK` всем модам). `webui_default=False` - как описано здесь.
Сами моды Профиль и Приложения (15.11.2026): их SHOW (значок в трее мода, повторный запуск, SHOW от хоста) при
`webui_default` открывает веб-вид: Приложения - основное окно на `mods/apps`, Профиль - свое окно
(`show_default` -> launch.open_profiles_webui / open_main_webui), Tk-окно -
команда `SHOW_TK` и пункт трея мода "🖥 Старый вид (Tk)"; без SHOW_TK (старый код) mod_host шлёт SHOW.
Окна модов в этом проекте не переделываем, кроме Цепочек (уже есть веб-вид).

### 1.4 app_list_page.py
Страница "Приложения цепочки" (`AppListPage`, `PageHost`, `rows_of`) используется **только внутри окон модов**
chains (chains_console.py:2078) и apps (apps_console.py:1324); в основном окне её нет. В веб-виде уже покрыта
`GET/POST/DELETE /api/chains/{cid}/apps` + `/api/open_path` (server.py:1369-1441) - раздел Цепочки.

---

## 2. Элементы: поведение, ключи, состояния

### 2.1 Построение ряда модов - `_create_mods_row` gui.py:6566
- `self._all_mods = mod_host.discover(log)` - все валидные моды (включённые и нет: кэши, relay, бэкапы);
  `self._mods` = только `mod_host.is_enabled(m)` (нет в settings `mods_disabled`, mod_host.py:232-243).
- Битый manifest (плохой JSON, id != имя папки, api > 2, entry вне папки, плохой порт...) -> мод пропущен, в лог
  "⚠️ [Mods] <dir>: skipped - <причина>" (mod_host.py:96-162, 178-205). Папки `.`/`_` пропускаются. Поиск:
  `APP_DIR/mods`, затем (frozen) `BUNDLE_DIR/mods`; первый по id выигрывает (mod_host.py:169-175).
- Порт мода: `V2S_MOD_PORT_<ID>` переопределяет `control_port` (mod_host.py:130-133, MODS_CONTRACT "Ports").
- Ряд строится сразу при `_build_main_ui` (НЕ отложенно): `_build_next_deferred_tab` 6620 / `_pending_tab_builders`
  6492 / `_ensure_tab_built` 6748 к модам не относятся (только Прокси, Опции, Бэкап, WSL, Локализация, Обновление;
  пауза `TAB_BUILD_QUIET_MS` 8000 мс пока стартуют прокси). Для веба значения не имеет.
- Набор модов читается **один раз при старте** - новый/удалённый мод или правка `mods_disabled` видны только после
  перезапуска хоста (нет рескана). `_build_profiles_tab` 6651 лишь перестраивает страницы при смене языка (12786).
- Лог: "🎛 [Mods] chains 1.0.0, apps 1.0.0, ..." (6585-6586).

### 2.2 Вкладка мода (второй ряд)
- **Клик (без перетаскивания) по вкладке = открыть мод** (`tab_drag.NotebookReorder(on_click=_on_mods_tab_click)`
  6534-6537, 6559-6564; tab_drag.py:282-295). То есть открытие окна мода - и при первом клике по уже выбранной вкладке.
  Выбор вкладки с клавиатуры окно не открывает.
- Перетаскивание меняет порядок -> settings `mods_tab_order` (MODS_TAB_ORDER_KEY gui.py:104) = список
  `"mod:<id>"`; при загрузке старый ключ `"profile"` тоже понимается (6522-6525, `_restore_tab_order` 6539,
  `_save_tab_order` 6552, лог "🗂 [GUI] tab order: ..."). Верхний ряд - `nav_tab_order` (группа settings-misc).
- Выбор вкладки "Моды" верхнего ряда -> анимация выезда второго ряда (`_on_nav_tab_changed` 6639, `_slide_down_mods`
  6598: шаг 15 мс, высота 36*ui_scale) - для веба только визуальный эффект.

### 2.3 "Открыть" - `open_mod(mod_id)` gui.py:6711 -> `mod_host.open_mod(m)` mod_host.py:396
В фоновом потоке (`_run_bg`), результат одной строкой в лог "<icon> [<id>] <результат>":
| Состояние | Действие | Результат |
|---|---|---|
| порт не отвечает PING | старт процесса (`launch_command`: frozen `exe --mod <id>`, dev `.venv\Scripts\pythonw.exe mods/<id>/main.py`) | `started` |
| PING ok, VERSION == code_stamp (или мод внутри onefile-бандла) | SHOW | `shown` |
| PING ok, код на диске новее, `carries_traffic` (chains, apps) | только SHOW - мод сам покажет "Обновить сейчас" | `shown (newer code waits - its connections are kept)` |
| PING ok, код новее, без трафика (profiles) | QUIT, ждать освобождения порта ≤3 с, старт | `restarted (newer code)` / `shown (old version)` |
| мода нет среди включённых | лог "🎛 [Mods] <id>: не установлен" | - |
Особенности:
- Chains при `settings.chains_ui != "tk"` (по умолчанию "web") на SHOW открывает **веб-окно** (`show_default`,
  chains_console.py:178-184, 2776-2778, 2872-2879) через `open_webui()` (app_window --mode live, порт 8765);
  `SHOW_TK` - Tk-окно.
- Apps / chains на `FOCUS <arg>` прокручивают и подсвечивают приложение / цепочку (apps_console.py:2477, chains 2789).
  `open_apps_mod`/`open_chains_mod` шлют FOCUS до 30 раз с паузой 0.3 с (`APPS_FOCUS_TRIES` 10251), пока мод
  поднимается; нет ответа -> лог "FOCUS <x>: no answer". Мод не установлен -> лог + статус-бар 5 с
  (`apps_mod_missing` / `chains_mod_missing`).

### 2.4 Чекбокс "Открывать вместе с программой" (gui.py:6699-6709)
- Только у мода с `autostart_setting` (profiles -> `profiles_console_autostart`, default **True**).
- Изменение -> `settings_manager.set_setting(key, bool)` сразу, без подтверждения.
- Применяется при старте хоста (`_start_mods` 6725): включено -> через 1.5 с (`MOD_SERVICE_START_MS` 8175)
  `open_mod` (окно); иначе `service`-мод -> `_start_service_mod` 6735 -> `ensure_running` (`--background`, без окна,
  PING каждые 0.3 с до 8 с; не поднялся -> лог "⚠️ [Mods] <id>: <name> не отвечает"). Выключенные моды не стартуют.
- BooleanVar не перечитывает settings: правка извне (веб) видна в Tk только после смены языка / перезапуска.

### 2.5 Заглушка "Нет модов" - только если включённых модов 0 (gui.py:6582-6584, 6667-6679).

### 2.6 Чего в основном окне НЕТ (важно для веба)
- **Перезапуск мода**: нет. Только в окне мода - `mod_update.UpdateNotice` "код обновлён, рабочие соединения
  сохранены" + "Обновить сейчас" (вопрос -> `spawn_restart` -> `mod_host --mod-restart <id> [--background]` ->
  QUIT, ожидание порта ≤20 с, старт; mod_update.py:29-100, mod_host.py:427-456). Проверка устаревания - в моде
  каждые 10 с (`CHECK_EVERY_S`, apps_console.py:402, у chains аналогично).
- **Включить / выключить мод**: нет UI. Только ручная правка settings `mods_disabled` + перезапуск хоста.
- **Статус мода (запущен / не отвечает / устарел код)** во вкладке "Моды" не показывается; косвенно - на Обзоре
  (устаревшая секция) и в логе.
- **Остановить мод**: нет (только QUIT по порту / выход из трея мода).

### 2.7 Секция мода на Обзоре (контракт для overview; данные - mods)
Из MOD_CARDS (mod_cards.parse, mod_cards.py:206-276), рисует `_mod_rows` 8412:
- Заголовок: `icon`, `name`, `count_text`, `button` (у profiles "+ Профиль" `sp_btn_create`, accent, `mod create`); если не live и
  мод включён - ещё "▶ Запустить" (`open_mod`).
- Подсказки: не live -> `mod_stale_hint` / `mod_disabled`; `hint` - на своей вкладке категории всегда, в общем
  списке - только если есть карточки или `hint_always`.
- Карточка (`_mod_card_model` 8461): `order_text` + `order_action`, `name` + `rename_action` (двойной клик),
  узловая часть хоста по `node_port` (точка статуса, "SystemProxy: <узел> :<порт>", гео, глобус) или `no_node_text`,
  `badges` (цвет из `mod_cards.COLORS`; `edit` - инлайн-правка с `validate:"ip"` -> ошибка `sp_err_bad_ip`, на blur
  отмена, `_mod_badge_edit` 8507; `action` - клик), `buttons` (`enabled`, `style`, `short` для узкой ширины),
  `select` (чекбокс в режиме выбора), `context_action` (ПКМ -> mod с x_root,y_root, 10398-10404).
- Секция: `reorder_action` (drop карточки -> ключи в новом порядке), `bulk_actions` (кнопки панели выбора при ≥1
  отмеченной, enabled от `min_selected`; profiles: "⬆ GUI_WSL" min 1, "🗑" min 2 (mods/profiles/texts.py:21-22)), `topology.label`.
- Действие kind `host` (белый список mod_cards.py:30-35, `_mod_host_action` 8556): `node.copy_ip <port>`,
  `node.bridge_setup <port>`, `node.show <port>` (вкладка узла в Прокси), `view.section <key>` (Обзор с вкладкой
  категории/группы, `_show_section` 8576). Kind `mod` -> `ACTION {"card","id","args"}` на порт мода в фоне,
  с PING и `ensure_running` (`_mod_deliver` 8601); выключенный мод -> лог + трей-уведомление `mod_disabled`;
  нет ответа -> `mod_not_answering` (лог + трей). Строка не переотправляется. Перед ACTION -
  `AllowSetForegroundWindow(-1)` (8585), чтобы всплывающее окно мода вышло на передний план.

---

## 3. Контекстные меню и диалоги
- Во вкладке "Моды" контекстных меню и диалогов **нет**; подтверждений нет.
- Связанные меню (рисуют другие группы, пункты - наши действия): "📦 Приложения ›" карточки прокси (10286),
  меню категории Приложения (10302), пункты модов в меню узла (8263; kind mod получает `[port, x_root, y_root]`),
  ПКМ по карточке мода (context_action -> меню рисует сам мод в своём процессе по экранным координатам).
- Диалоги, которые открывают моды по ACTION (переименование профиля, привязка узла, удаление и т.д.) - Tk-окна
  процесса мода, всплывают поверх; веб их не рисует.
- Ошибка ввода IP в бейдже - messagebox `sp_err_bad_ip` хоста (8519).

## 4. Фоновое поведение
| Что | Где | Период |
|---|---|---|
| Пуш карточек мода `MOD_CARDS <id> <json>` (IPC поток), смена -> refresh_overview | `_ipc_mod_cards` 8323; мод пушит на изменение и heartbeat ~15 с | live пока пуш < 45 с (`LIVE_SECONDS` mod_cards.py:24) |
| Пуш тегов узлов `MOD_NODE_TAGS` -> refresh_overview + route lock всех узлов | `_ipc_mod_node_tags` 8285 | теги не истекают, `keep_fresh` - только у live мода |
| Наблюдатель живости секций live<->stale | `_mod_watch_start`/`_mod_watch` 8344-8365 | `MOD_CARDS_WATCH_MS` 5000, останавливается, когда live-модов нет |
| Кэш на диске `APP_DIR/runtime/mods/<id>/cards.json`, `node_tags.json` `{saved_at, data}` | `CardsStore._write_cache` mod_cards.py:353, mod_nodes.NodeTagsStore | пишется атомарно при **изменённом** пуше; грузится при старте для всех установленных модов |
| REFRESH живым модам (дебаунс 300 мс) | `_mod_notify_refresh` 8652, `_refresh_views` 8667 (⟳, IPC REFRESH 13837) | по событию |
| EVENT модам: `backup_restored` (12221), `services_restarted` (13521) | `_mod_event` 8648 | по событию |
| Отказ пуша - лог один раз на причину | `_mod_push_refused` 8314 | |
| Старт модов с хостом | `_start_mods` 6725 (вызов 6251) | +1.5 с после IPC |
| Свежесть IP закреплённых узлов (keep_fresh) | `_tagged_upkeep` 14261 | `FRESH_UPKEEP_PERIOD_S` |
| Устаревание кода мода | в процессе мода (mod_update.is_stale) | 10 с |
Во вкладке "Моды" таймеров нет - страницы статичны.

## 5. Источники данных и действия

### 5.1 Порты и протоколы
- Хост IPC `127.0.0.1:10199` (`V2S_IPC_PORT`), строка -> строка JSON. Команды с аргументами - только из
  `COMMANDS_WITH_ARGS` (ipc_server.py:60-63); прочие имена -> `on_other` -> relay модам по `ipc_commands`
  (`_ipc_on_other` 8868; у profiles: GET_SYSTEM_PROFILES, SP_*). Новые команды хоста нужно добавить и в
  `COMMANDS_WITH_ARGS`, и в `mod_host.HOST_IPC_COMMANDS` (mod_host.py:43-48), иначе мод может их перехватить.
- Порты модов (строка -> строка): chains 10196 (`V2S_MOD_PORT_CHAINS`), apps 10197, profiles 10198.
  Общие глаголы: `PING`->OK, `VERSION`->code stamp, `SHOW`, `QUIT`, `REFRESH`, `EVENT <name> <json>`;
  apps: `FOCUS <app_sys>`; chains: `FOCUS <cid>`, `SHOW_TK`, `NEW`, `START/STOP`, `STATE`, `VIEWS/VIEW`, `CHECK`, `LOG`
  (chains_console.py:2767-2861; клиент - webui_proto/backend/mod_client.py); profiles: `ACTION <json>`, `IPC <line>`
  (profiles_console.py:1600-1631). У apps **нет** `STATE` (состояние TUN наружу не отдаётся).

### 5.2 Таблица: действие / данные -> как получить
| Действие / данные | Чем сейчас | Есть IPC/порт? | Решение для веб-бэкенда |
|---|---|---|---|
| Список модов: id, icon, name/description (ru/en), version, api, control_port, service, carries_traffic, autostart_setting, enabled | `mod_host.discover()` + `is_enabled` (чистый Python, читает manifest + settings) | `MOD_LIST` (только id/version/api/enabled) | бэкенд зовёт `mod_host.discover()` сам (read-only); MOD_LIST не нужен |
| Порядок вкладок модов | settings `mods_tab_order` | - | settings_manager get/set напрямую (как chains пишет settings) |
| Запущен ли мод | PING порта мода | порт мода | PING из бэкенда (таймаут 0.5-1 с, в потоке) - безопасно, ничего не запускает |
| Код новее запущенного ("ждёт обновления") | `VERSION` vs `mod_host.code_stamp(m)` | порт мода | бэкенд сравнивает сам (не для мода внутри onefile-бандла: `_inside_bundle`) |
| Открыть окно мода (+FOCUS) | `open_mod` / `open_apps_mod` / `open_chains_mod` в хосте | **нет** (только `SHOW` на порт мода, без старта и без проверки версии) | **новая IPC `MOD_OPEN`** (5.3) - хост делает ровно то же, что Tk (лог хоста, проверки, старт тем же интерпретатором); fallback при хосте down - `mod_host.open_mod(m)` из бэкенда (frozen ок; dev - см. 9.4) |
| Цепочки: открыть | внутри веба - роут раздела; Tk - `POST /api/mod/show_tk` (есть) | SHOW_TK есть | без новой IPC |
| Автостарт (profiles_console_autostart) | settings | - | settings_manager.set_setting напрямую |
| Live/stale секции мода, saved_at | память хоста `CardsStore.live/cached` | **нет** | v1: кэш-файл `runtime/mods/<id>/cards.json` (актуальное содержимое, т.к. пишется при каждом изменении) + PING как признак живости; точно - **новая IPC `MOD_STATE`** |
| Секция карточек мода (для Обзора) | `_mod_sections` 8378 | **нет** | v1: кэш-файл + `mod_cards.parse`; лучше **новая IPC `MOD_SECTIONS`** (тот же объект, что рисует Tk, + live) |
| Теги узлов (label/badges/menu/protected/links) | `NodeTagsStore.merged(port, flags)` | **нет** | v1: `runtime/mods/<id>/node_tags.json` + `mod_nodes.NodeTagsStore.load_cached` + флаги узла из `NODE_LIST`; либо добавить готовые `mod_label/mod_badges/mod_menu/protected` в NODE хоста (`_node_dict` 8745) - **расширение NODE_LIST** (предложение для proxies/overview) |
| Действие карточки kind `mod` | `_mod_deliver` (PING, ensure_running, ACTION) | порт мода (`ACTION`) | бэкенд сам: `mod_host.is_enabled` -> PING -> `ensure_running` -> `send_control(m, "ACTION ...")` + `AllowSetForegroundWindow(-1)` (процесс pywebview - передний план, разрешение даёт он). Новой IPC не нужно |
| Действие kind `host` `node.show` / `view.section` | Tk-навигация | `NODE_SHOW` есть (поднимает **Tk**-окно) | в вебе - навигация SPA (Прокси/узел, Обзор/категория); IPC не нужна |
| `node.copy_ip` | `copy_proxy_ip` | - | клиент: IP из данных узла в буфер (как в overview) |
| `node.bridge_setup` | `open_bridge_setup` | `NODE_BRIDGE_SETUP` есть (Tk-диалог) | v1: IPC NODE_BRIDGE_SETUP (Tk-диалог) или веб-диалог группы proxies |
| Инлайн-правка бейджа (`edit`, validate ip) | `_mod_badge_edit` | порт мода (ACTION) | валидация ip на бэкенде (ipaddress) -> 422 `sp_err_bad_ip`; затем ACTION с текстом |
| Bulk-действия секции | `_mod_section_action` | порт мода | ACTION с ключами отмеченных |
| Приложения: членства прокси, список приложений/подгрупп | `apps_model.load()/memberships()/subgroups()` | - | бэкенд читает apps_model (как chains-веб) |
| Открыть «Приложения» на приложении | `open_apps_mod(app_sys)` | нет | `MOD_OPEN apps <app_sys>` |
| Открыть цепочку (бейдж On-Bridge/резерв, "Расширенно…") | `open_chains_mod(cid)` | `FOCUS` на 10196 | в вебе - роут `/mods/chains?focus=<cid>`; опционально `POST /api/chains/{cid}/focus` для Tk |
| Перезапуск мода ("Обновить сейчас") | только в окне мода, `mod_update.spawn_restart` (mod_update.py:29) | helper `--mod-restart` (mod_host.py:427-456) | в основном Tk-окне нет; если делать (9.2) - бэкенд запускает отсоединённо `mod_host.restart_command(id, background=True)` (как spawn_restart; сам mod_update не импортировать - он тянет tkinter на уровне модуля) |
| Включить/выключить мод | нет UI | - | вне объёма (9.3) |

### 5.3 Нужные новые IPC-команды хоста (минимум)
1. **`MOD_OPEN <id> [<focus>]`** -> `{"ok":true,"started":true}` сразу (работа в фоне хоста, как `open_mod` /
   `open_apps_mod` / `open_chains_mod`; результат - строка лога хоста). Ошибки: `{"ok":false,"error":"mod not
   installed"|"mod disabled"|"bad arguments"}`. Обязательна: только так открытие из веба = открытие из Tk
   (тот же интерпретатор/venv, тот же лог, проверка версии с restart у profiles).
2. **`MOD_STATE`** -> `{"ok":true,"mods":[{"id","enabled","cards_live":bool,"tags_live":bool,
   "cards_saved_at":epoch|null,"section_key":str|null}]}` - из `CardsStore.live/cached` и `NodeTagsStore.live`.
   Желательна (точная живость = как Tk-подсказка "не запущен: данные на HH:MM"); без неё - PING-приближение.
3. **`MOD_SECTIONS [<key>]`** -> `{"ok":true,"sections":[{"mod","live","saved_at","data":<parsed push>}]}` -
   `_mod_sections(key)`. Нужна Обзору (группа overview); при отсутствии - чтение кэш-файлов.
4. (Расширение, не новая команда) NODE в `NODE_LIST`: `mod_tags` = `_node_tags_for(inst)` (label, label_color,
   badges, links, menu, protected) - чтобы вебу не мержить теги самому. Решает группа proxies/overview.
Все - в `COMMANDS_WITH_ARGS` (ipc_server.py:60) и `HOST_IPC_COMMANDS` (mod_host.py:43); MOD_SECTIONS - в
`QUIET_COMMANDS` (большой ответ, часто).

## 6. Предлагаемые эндпоинты (`backend/main_ui/mods.py`)

Существующие эндпоинты Цепочек (`/api/chains/...`, `/api/events`, `/api/mod`, `/api/mod/show_tk`, `/api/main` POST)
**не переносятся** - раздел "Моды -> Цепочки" использует их как есть. Внимание: `POST /api/main` уже занят
("⌂ vless2socks" = host SHOW, server.py:1046); новые пути только `/api/main/...` с подпутями - конфликта путей нет,
но в Фазе B стоит решить, оставить ли его (9.6).

| Метод | Путь | Тело | Ответ / поведение |
|---|---|---|---|
| GET | /api/main/mods | | `{mods:[Mod], order:[id], folder, host_up, mock?}`; Mod = `{id, icon, title, about, version, api, control_port, service, carries_traffic, enabled, autostart:{key, value}|null, running:bool|null, code_stale:bool|null, cards:{live, saved_at, section_key}|null, web:bool}` (`web` = есть встроенный веб-раздел: только chains). `running/code_stale` - PING/VERSION (live), mock в sandbox |
| PUT | /api/main/mods/order | `{order:[id]}` | пишет `mods_tab_order` как `["mod:<id>",...]` -> `{ok}`; 422 на неизвестный id |
| POST | /api/main/mods/{id}/open | `{focus?:str}` | live: IPC `MOD_OPEN id focus` (хост down -> 503 "vless2socks не отвечает" или fallback 9.4); sandbox: `{ok:true, mock:true}`. 404 не установлен, 409 выключен |
| PUT | /api/main/mods/{id}/autostart | `{on:bool}` | settings[autostart_setting]=on -> `{ok, value}`; 404 нет такого ключа у мода |
| GET | /api/main/mods/{id}/status | | `{running, version_stamp, code_stamp, code_stale, cards_live, tags_live}` (для ручного обновления) |
| POST | /api/main/mods/{id}/restart | | (только если решено 9.2) `restart_command(id, background=True)` Popen -> `{ok, started}`; для carries_traffic - фронт обязан спросить подтверждение |
| GET | /api/main/mods/sections?key= | | секции карточек модов (для Обзора): `[{mod, live, saved_at, enabled, section}]` (MOD_SECTIONS или кэш) |
| POST | /api/main/mods/{id}/action | `{card?:str, action:{kind,id|cmd,args}, text?:str, keys?:[str], pointer?:[x,y]}` | kind mod: проверка `mod_cards.check_action`, validate ip (422 `sp_err_bad_ip` "Это не IP-адрес."), PING/ensure_running/ACTION в фоне -> `{ok, delivered:"sent"|"started"|"disabled"|"no_answer"}`; kind host: `{ok, navigate:{tab:"overview",section:key}|{tab:"proxies",port}}` (выполняет фронт) или copy_ip -> `{ip}` |
| GET | /api/main/mods/apps/memberships?sid= | | `[{app_sys, title, position}]` (apps_model.memberships) - пункт "📦 Приложения ›" |
| GET | /api/main/mods/apps/summary | | `[{instance, app, sys, n, subs:[{proto, proto_title, n, sys, auto}]}]` - меню категории и подзаголовки |
| GET | /api/main/mods/node_tags?port= | | `merged` тегов (если не расширим NODE_LIST) |

SSE (общий канал оболочки `/api/main/events`, событие нашей вкладки):
- `mods` `{mods:[{id, running, code_stale, cards_live}]}` - при подключении и только при изменении; бэкенд
  опрашивает PING/VERSION модов ~3-5 с (в потоке, не в event loop) и `MOD_STATE` если есть.
- `mod_sections` `{mod, live, rev}` - изменилась секция/живость (опрос mtime кэш-файлов или MOD_SECTIONS) -> Обзор
  перезапрашивает секции.
- `mod_action` `{mod, id, delivered}` - итог фоновой доставки ACTION (для тоста "Профиль не отвечает").
- `changed` `{reason:"apps"|"mods_order"|"settings"}` - смена `apps` / порядка / autostart извне (mtime settings.json).

## 7. React-компоненты и data-testid
`src/main/mods/`:
- `ModsTab.tsx` - второй ряд (Tabs) по `GET /api/main/mods`, drag-reorder (dnd-kit или существующий паттерн) ->
  PUT order. testid: `mods-tabs`, `mods-tab-<id>`, `mods-empty` (заглушка "Моды не установлены" + путь `folder`).
- `ModPage.tsx` - страница мода: `mod-page-<id>`, `mod-title`, `mod-about`, `mod-version`, `mod-open-<id>`,
  `mod-autostart-<id>` (Switch/Checkbox), `mod-status-<id>` (бейдж: работает / не запущен / ждёт обновления /
  выключен), `mod-restart-<id>` (если 9.2).
- `ChainsSection.tsx` - обёртка существующего chains `App` (переименовать в `ChainsApp`) на роуте
  `/mods/chains`: свой header цепочек без "⌂ vless2socks" (вместо него - навигация оболочки), кнопка
  "Старый вид" (`/api/mod/show_tk`) сохраняется; SSE `/api/events` открывается только пока раздел смонтирован;
  `?focus=<cid>` -> `select(cid)`. testid цепочек (frontend/TESTIDS.md) не меняются. Тесты: `mods-section-chains`.
- `src/main/shared/useModActions.ts` - `openMod(id, focus?)`, `openApps(sys?)`, `openChain(cid)` (= навигация),
  `runCardAction(...)` - общий хук для Обзора/Прокси.
- `src/main/shared/ModSection.tsx` (если Обзор возьмёт) - секция карточек мода по контракту MOD_CARDS:
  `mod-section-<mod>`, `mod-section-start-<mod>` ("▶ Запустить"), `mod-stale-hint-<mod>`, `mod-card-<mod>-<key>`,
  `mod-card-btn-<name>`, `mod-badge-<i>`, `mod-bulk-<name>`.
- Мок: `src/main/mock/mods.ts` - три мода (chains web, apps service, profiles с autostart), состояния
  running/stale/disabled, секция profiles из 2-3 карточек.

## 8. e2e (sandbox) и опасное
Сценарии `e2e/tests/ui.main.mods.spec.ts` (mock UI) и API-смоук (sandbox backend):
1. Ряд модов: 3 вкладки в порядке `mods_tab_order`; перетаскивание -> PUT order -> после reload порядок сохранён (sandbox settings).
2. Страница мода: заголовок/описание ru и en (смена языка), "Версия 1.0.0".
3. "Открыть" apps/profiles -> `POST /open` -> тост "открыто"; ответ `mock:true`. Выключенный мод в `mods_disabled` -> вкладки нет; 0 модов -> заглушка с путём.
4. Чекбокс автозапуска profiles -> PUT -> GET показывает новое значение; у chains/apps чекбокса нет.
5. "Цепочки" -> встроенный раздел отрисован (ChainList), `?focus=chain-2` выделяет цепочку; "Старый вид" -> `mock:true`.
6. Статусы: mock running=false -> бейдж "не запущен"; code_stale -> "ждёт обновления" (+ подтверждение, если 9.2).
7. SSE `mods` меняет бейдж без перезагрузки.
8. Действие карточки kind mod -> `delivered:"sent"`; validate ip с "abc" -> 422 и текст ошибки; kind host view.section -> навигация на Обзор.
9. `apps/memberships` для sid из sandbox settings `apps`.
Опасно (никогда в тестах): PING/VERSION/ACTION/SHOW/QUIT на 10196-10198 и `MOD_OPEN`/любой IPC на 10199 живого
хоста; `mod_host.open_mod`/`ensure_running`/`restart_command` (стартуют процессы модов, chains поднимает xray-цепочки,
apps - TUN с правами админа); запись живого settings.json (`mods_tab_order`, `profiles_console_autostart`).
Мок: в sandbox `ModsRuntime` подменяется фейком (running/stale из словаря, open/restart -> `mock:true`), список модов -
реальный `mod_host.discover()` (только чтение manifest) или фикстура `PROTO_DATA_DIR/mods/*/manifest.json`;
`V2S_MOD_PORT_*`/`V2S_IPC_PORT` в тестах - на свободные порты (как tests/__init__.py), чтобы даже ошибка не дошла до
рабочего приложения; бэкенд в sandbox отказывается слать что-либо на порты модов (guard как `meta.sandbox`).

## 9. Неясности и решения
1. **Клик по вкладке мода**: в Tk клик = сразу открыть окно мода. В вебе предлагаю: клик показывает страницу мода
   (кнопка "Открыть окно"), а для chains - встроенный раздел. Нужно подтверждение пользователя.
2. **Кнопки "Перезапустить / Обновить" мода в основном окне**: в Tk их нет (только в окнах модов). Добавлять ли
   в веб бейдж "код обновлён" + "Перезапустить" (с вопросом; для chains/apps - "оборвутся соединения")? По умолчанию
   - только бейдж статуса без кнопки (соблюдаем правило 13.11.2026 "carries_traffic не перезапускать само").
3. **Включение/выключение модов** (`mods_disabled`): UI нет нигде; хост читает набор модов только при старте.
   Предлагаю не делать в этом проекте (или только показывать выключенные серым с подсказкой).
4. **Открытие в dev-режиме без хоста**: `mod_host.launch_command` в процессе веба берёт `APP_DIR/.venv/pythonw.exe`
   (если есть) - корректно; если нет - `sys.executable` веба (`webui_proto/.venv`), где нет зависимостей модов.
   Решение: основной путь - `MOD_OPEN` через хост; при хосте down - 503 с текстом, без fallback (проще и безопаснее).
5. **Chains SHOW открывает веб-окно** (`chains_ui="web"`): если основной веб уже открыт на 8765, `open_webui` мода
   откроет второе pywebview-окно с корнем SPA (оболочкой), а не цепочками. Нужно: app_window `--app chains` /
   параметр URL `#/mods/chains`, и при наличии основного веб-окна - фокус его раздела вместо второго окна.
   Координация с Фазой B/D (app_window, chains_console.webui_command).
6. **`POST /api/main` (host SHOW) в API цепочек** и префикс `/api/main/...` - оставить старый путь как алиас или
   переименовать в `/api/host/show`. Решение Фазы B.
7. **Живость секций без новой IPC**: PING ≠ "пушил за 45 с" (мод может отвечать, но не пушить при ошибке стора).
   Делать ли `MOD_STATE`/`MOD_SECTIONS` сразу (правка хоста) или v1 на кэш-файлах.
8. **Теги узлов**: мерж в вебе (кэш-файлы + флаги) или расширение NODE_LIST полем `mod_tags` - решить вместе с
   proxies/overview, чтобы не было двух реализаций `merged`.
9. **Порядок вкладок**: общий ключ `mods_tab_order` с Tk (Tk применяет только при старте) - предлагаю общий.
10. **Действия модов, открывающие Tk-всплывашки по x_root/y_root** (context_menu, node_menu): из веба координаты
    экрана неизвестны точно - передавать `window.screenX + clientX` (pywebview) или центр окна. Принять как есть.
11. Мёртвые i18n-ключи `nav_profile`, `profiles_console_*` - в веб не переносить.

## 10. Дополнения 18-23.11.2026 (Цепочки и Приложения)
Требования к модам, сделанные после фазы A; подробности - в контрактах, здесь только суть и ссылки.
1. **Резервный узел 2** (18.11.2026). Вторая служебная резервная цепочка (слот 2, спец-id `"@reserve2"`, флаг цепочки
   `reserve_node: 2`, имя «Резервный узел 2»), устроена как «Резервный узел» (Р1): свои звенья, авто, наборы, Прямой
   режим при создании, не удаляется, в списке сразу после Р1. Включается settings `reserve2 {enabled, default_all}`
   (оба false) - в ⚙ окна Цепочек и ⚙ ряда модов сразу после «Резервного узла»; работает только при включённом
   `parallel_nodes` (общий выключатель резервов), иначе переключатель недоступен. Через «＋ резерв» на одно звено (и в
   список единицы / сабцепочки) можно поставить до двух резервных узлов - `"@reserve"` и `"@reserve2"` (решение
   пользователя 18.11.2026); запрещены повтор того же id, резерв сам на себя и цикл (`RESERVE_LOOP`, в т.ч. через
   Главный узел); оба id считаются в лимит 3 резерва на уровень. Контракт - docs/RESERVE2_DONOR_CONTRACT.md §1, API -
   webui_proto/API.md «Reserve node 2».
2. **Донор прокси вне очереди** (18.11.2026). settings `donor_nodes` (bool, нет ключа = true; от `parallel_nodes` не
   зависит). Только для Главного узла и включённых Р1/Р2: если уровень (звено или звено 1 единицы) мёртв целиком
   (свой прокси и все резервы, включая `@reserve*` и default_all) не меньше 6 с и авто-подбор / откат Главного на
   прямые не помогли, мод цепочек берёт живой рабочий прокси ДРУГОЙ цепочки и ставит его ПОСЛЕДНИМ членом лестницы
   уровня (звено 1 обычной цепочки без живого моста - через сокет донора). Донор живёт только в памяти Watcher: не
   пишется в settings, не занимает лимит 3, не меняет держателя моста. Снятие - когда свой член уровня непрерывно
   работает 60 с (`donor_release`); мёртвый донор - плохой на 120 с и следующий (`donor_rotate`); смена звеньев,
   выключение настройки или непригодность донора - снять сразу. В схеме - карточка `donor-node`, у цепочки-донора
   `donor-lent`. Контракт - RESERVE2_DONOR_CONTRACT.md §2, API - API.md «Out-of-queue donor».
3. **Блок Watcher и авто-подбор цепочек** (18-19.11.2026). Узел на паузе Watcher или в его стоп-листе
   (runtime/watcher_backoff.json, `chains_model.watcher_hold`) на время блока выходит из пула авто-подбора: звено /
   единица с авто-подбором или пулом моста (`chains_model.picked_hold`, не 🔒) его не запускает и переходит на другой
   живой узел пула; другого нет - ждёт (единица - killswitch, у Главного / Р1 / Р2 - донор, обычная цепочка с
   авто-звеном 1 - остановка, лог `reason=watcher_hold`); после снятия блока узел снова в пуле (назад никого не
   переносят). Звено 🔒 или заданное вручную держит свой узел - схема только помечает его «⛔ Watcher» (подсказка
   `hold_tip`). Пробел: авто-звенья 2..N не уходят с живого держанного узла, пока он не откажет. Код:
   `chains_units._unit_hold` / `_donor_open`, `chains_watcher._hop1_hold`; тест
   webui_proto/backend/test_watcher_hold_pool.py.
4. **Приложения: дубль цепочки** (19.11.2026). settings `apps_chain_clone` (bool, нет ключа = false). Выключено -
   приложение подключается к выбранной обычной цепочке напрямую, без копии; включено - получает личную копию (owner =
   приложение, свой порт; повторный выбор той же цепочки берёт ту же копию). Служебные On-Bridge копируются всегда.
   UI - ⚙ в шапке раздела Приложения (модальное окно, переключатель «Подключать к цепочке без дубля» = инверсия
   ключа). API и testid - api_mod_apps.md.
5. **Общие VLESS-прокси Главного и Резервных узлов, постепенное схождение и сигналы резервов** (23.11.2026). settings
   `main_reserve_shared_vless` (bool, нет ключа = true; переключатель в ⚙ окна Цепочек и в ⚙ ряда модов сразу под
   донором). Главный узел и Р1/Р2 могут занимать одни и те же VLESS-прокси без взаимного `BRIDGE_TAKEN` и вытеснения
   в `BridgeClaims` (обычные цепочки, не-VLESS и единицы одной цепочки остаются строго эксклюзивными), при переподборе
   предпочитают подтверждённо работающие VLESS и при нехватке свободных доноров могут делить единственного рабочего
   VLESS-донора. При получении донорского VLESS или смене на сабцепочку переключение Главного и Р1/Р2 на один рабочий
   VLESS происходит постепенно (`SharedVlessCoordinator`: по одному узлу за раз, с выдержкой 10 с и паузой 15 с, только
   после подтверждённой сквозной связи до конечной точки цепочки). Резервные узлы Р1/Р2 после 15 с непрерывной
   устойчивой работы построенной цепочки передают сигнал донорам и сабцепочкам (`reason=reserve_stable_signal`: снятие
   bad-меток, сброс backoff, пробуждение потоков переподбора), чтобы получить реальный рабочий VLESS-прокси. Контракт -
   docs/SHARED_VLESS_MAIN_RESERVE_CONTRACT.md, API - API.md «Shared VLESS for Main & Reserve nodes».
