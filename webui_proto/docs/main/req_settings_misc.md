# req_settings_misc - Настройки, Бэкап, WSL-изоляция, Локализация, Обновление, главное окно, трей

Фаза A, группа 4 (settings-misc). Только разбор кода, ничего не запускалось. Ссылки `файл:строка` даны по рабочему
дереву на 14.11.2026 (gui.py 14555 строк). Реестр IPC хоста вынесен в отдельный файл `req_ipc.md`, здесь на него
даются ссылки (`IPC:<КОМАНДА>`).

Обозначения в таблицах:
- **Применение**: `сразу` - читается при каждом использовании, запись в settings.json сразу работает и в хосте;
  `хост` - хост держит значение в памяти (Tk-переменная, объект, диспетчер), одной записи в файл мало, нужна
  команда хосту; `рестарт` - действует только после перезапуска хоста.
- **Ключ** - ключ settings.json (`settings_manager.DEFAULT_SETTINGS`, settings_manager.py:40-82). Ключа нет в
  DEFAULT_SETTINGS - помечено `(нет в DEFAULT)`; тогда значение по умолчанию задаёт место чтения.
- settings.json пишется целиком атомарно (`save_settings` settings_manager.py:149, tmp + os.replace, 6 повторов
  при PermissionError); `set_setting` = load + изменить ключ + save (settings_manager.py:185). Читается с кэшем по
  mtime/size (settings_manager.py:110). Хост и моды пишут один файл - гонки "последний пишущий выигрывает" на уровне
  всего словаря (load-modify-save без блокировки).
- `get_setting(key, default)`: при `default is not None` берётся переданный default, а не DEFAULT_SETTINGS
  (settings_manager.py:177-182). Отсюда расхождения значений по умолчанию (см. раздел 9).

---

## 1. Карта UI

### 1.1 Главное окно (`VlessApp`, gui.py:6189; `_build_main_ui` gui.py:6362)
```
VlessApp (tk.Tk)  title = t("app_title")  "vless2socks — Multi Proxy Manager & SOCKS5 Tunnel Hub"   gui.py:6205
├─ top_bar (шапка, высота 46, bg surface)                                                     gui.py:6364
│  ├─ title_badge / workspace_btn  MacButton primary: имя показанного WorkSpace + "▾"           gui.py:6368  -> open_workspace_menu (группа overview)
│  ├─ ws_add_btn "+"  ghost                                                                    gui.py:6375  -> open_workspace_create_dialog (overview)
│  ├─ count_label  t("count_summary") "Вкладок: {total} | Активных: {running}"                   gui.py:6379  (_update_header_stats 13134; область = WorkSpace)
│  ├─ [справа налево] add_proxy_btn  t("btn_new_tab") "＋ Добавить SOCKS"  success               gui.py:6385  -> add_new_instance (proxies)
│  ├─ add_conf_btn  t("btn_conf_batch") "📦 Пакет .conf" + Tooltip t("cb_tip")                    gui.py:6391  -> open_conf_batch_dialog (proxies)
│  ├─ restart_container (split-кнопка)                                                         gui.py:6398
│  │  ├─ btn_restart_services "🔄 RestartServices" (t btn_restart_services) primary              gui.py:6403  -> execute_restart_services()
│  │  └─ btn_restart_arrow "▼"/"▲" secondary                                                    gui.py:6410  -> toggle_restart_services_menu
│  ├─ btn_refresh_ui (иконка refresh, Tooltip t("refresh_ui_tip"))                              gui.py:6421  -> manual_refresh_ui (6356)
│  └─ btn_update_version "⬆ Обновить версию {ver}" violet - показывается ТОЛЬКО когда есть релиз  gui.py:6430, показ в _refresh_update_ui 12668
├─ nav_notebook (ttk.Notebook, стиль "TNotebook.Tab" padding [14,7], bold 9)                    gui.py:6435-6454
│  вкладки (порядок по умолчанию, ключи порядка _nav_tab_keys gui.py:6510):
│  overview  t("nav_overview")      "🏠 Обзор"                 строится сразу            (группа overview)
│  mods      t("nav_mods")          "🎛 Моды"                  второй ряд вкладок модов  (группа mods)
│  proxies   t("nav_proxies")       "🛡️ Прокси"                отложенно                 (группа proxies)
│  options   t("nav_options")       "⚙️ Опции"                 отложенно   -> 1.2
│  backup    t("nav_backup")        "💾 Бэкап и безопасность"  отложенно   -> 1.3   (короткая "💾 Бэкап")
│  wsl       t("nav_wsl_isolation") "🛡️ WSL Изоляция"          отложенно   -> 1.4   (короткая "🛡️ WSL")
│  localization t("nav_localization") "🌐 Локализация"         отложенно   -> 1.5   (короткая "🌐 Язык")
│  update    t("nav_update")        "⬆ Обновление"             отложенно   -> 1.6
└─ (нет статус-бара: self.status_bar нигде не создаётся, см. 9.1)
Всплывающие окна шапки:
├─ restart_menu_win (Toplevel без рамки, topmost, выезжает вниз за 7 шагов по 12 мс)         open_restart_services_menu 13177
│  ├─ "⚙️  Настройки RestartServices" (t restart_menu_title)
│  ├─ 4 строки: метка-ссылка + OrangeCheckbox
│  │   "🐧  Restart WSL"            restart_wsl          (t lbl_restart_wsl)
│  │   "💼  Restart WorkProxy"      restart_work_proxy   (t lbl_restart_work_proxy)
│  │   "⚙️  Restart SystemProxy"    restart_system_proxy (t lbl_restart_system_proxy)
│  │   "✈️ ... TelegramProxy ..."   restart_telegram_proxy (_telegram_menu_label 11275, обновляется раз в 1 с)
│  └─ подсказка t("restart_menu_hint") "Галочки — общий перезапуск; клик по названию — только этот сервис"
└─ RestartHUDWindow (полупрозрачный лог справа внизу, topmost, alpha 0.92, автозакрытие 20 с, 📌, ✕)  gui.py:5940
```

### 1.2 Вкладка "⚙️ Опции" (`_build_options_tab` gui.py:11583)
Прокручиваемый canvas, колесо мыши (bind_all на Enter/Leave). Заголовок t("options_title") "Параметры и поведение
приложения", подзаголовок t("options_subtitle"). Карточки сверху вниз:
```
O1 Раскладка окна  t("opt_layout_title")                                     gui.py:11624
   описание t("opt_layout_desc")
   5 кнопок пресетов (responsive.LAYOUTS): "<имя> · WxH"                       gui.py:11633
       mini "Мини (боковая панель)" 560×920 · snap "Половина экрана (Snap)" 768×920 · compact "Компакт 4:3" 900×680
       standard "Стандарт 16:10" 1280×800 · wide "Широкая 16:9" 1536×864         responsive.py:36-42
   layout_status_lbl t("lbl_layout_current") "Сейчас: {name} · {w}×{h}"   (обновляет _relayout 9839)
   [x] t("opt_layout_aspect") "Удерживать разумные пропорции окна ..."       window_aspect_lock
O2 🖼 Вид  t("opt_view_title")                                               gui.py:11657
   [x] t("opt_sp_pin_top") "SystemProfile - закрепить сверху"  + описание   sp_pin_top
O3 ⛓ On-Bridge через цепочки  t("opt_onbridge_title") + описание             gui.py:11671
   [кнопка] "⛓ Перенести On-Bridge на цепочки…" (t onbridge_migrate_menu)   -> _onbridge_migrate_flow 7943
   [x] t("opt_sp_geo_block") "Цепочки SystemProfile: никогда не через российские и белорусские IP" + описание  sp_chain_geo_block
O4 Добавлять прокси начиная с порта  t("opt_start_port_title")                gui.py:11691
   [Entry 7 симв.] + [кнопка "💾 Сохранить" t(btn_save_start_port)] + статус-метка   proxy_start_port
   описание t("opt_start_port_desc", min=1024, max=55535)
O5 [x] t("opt_force_port_takeover_title") "Принудительное подключение" + описание   force_port_takeover   gui.py:11719
O6 [x] t("opt_launch_at_startup_title") "Запуск вместе с системой" + описание       launch_at_startup     gui.py:11736
O7 [x] t("opt_start_minimized_tray_title") "Запускать в Трее" + описание            start_minimized_tray  gui.py:11755
O8 Watcher: паузы между попытками подъёма  t("opt_watcher_intervals_title") + описание   gui.py:11772
   метка t("opt_reconnect_intervals_lbl") "Интервалы переподключения (секунды):"
   [Entry 32 симв., контекстное меню буфера] + [кнопка "↺ Сбросить по умолчанию" t(btn_reset_intervals)]   reconnect_intervals
   подсказка t("opt_reconnect_intervals_desc")
O9 ⟳ Watcher: авто-ротация  t("opt_auto_rotation_title") + описание             gui.py:11827
   "Серверов VLESS:" [Spinbox 0..200]      auto_rotation_vless_count
   "Серверов AmneziaWG:" [Spinbox 0..200]  auto_rotation_awg_count
O10 ✈️ Порт виртуального сокета TelegramProxy  t("opt_tg_proxy_port_title") + описание   gui.py:11853
   "Порт прослушивания:" [Entry 12] + [кнопка "↺ Сбросить на 9910"] + tg_port_status     telegram_proxy_port
   [кнопка с иконкой Telegram] t("btn_copy_tg_link_options") "Copy Telegram Proxy Link"  -> _copy_tg_proxy_link 11177
Футер: t("opt_saved_hint") "✓ Изменения сохраняются автоматически в settings.json и действуют после перезапуска"
```

### 1.3 Вкладка "💾 Бэкап и безопасность" (`_build_backup_tab` gui.py:11940, backup_manager.py)
Заголовок t("backup_title") "Зашифрованный бэкап и безопасность (AES-256-GCM)", подзаголовок t("backup_subtitle").
```
B1 LabelFrame "🔑 Мастер-пароль шифрования" (t master_pwd_title) + t("master_pwd_desc")   gui.py:11961
   "Пароль:" [Entry show="•", предзаполнен сохранённым паролем] [👁️/🙈] [💾 Сохранить пароль]
   "SHA-256 Отпечаток:" fp_label "XXXX XXXX XXXX XXXX" (живой пересчёт на каждую клавишу) / "—"
B2 LabelFrame "Папка для бэкапов: & Автоматический бэкап"                                   gui.py:12007
   "Папка для бэкапов:" [Entry путь] [📁 Обзор...]
   [x] "Автоматический бэкап"  "Интервал (часов):" [Entry 5]  "Последний бэкап: {time}"
   описание t("lbl_auto_backup_desc")
   [Экспортировать снимок (.hbak)] (зелёная)  [Выбрать и восстановить (.hbak)] (жёлтая)
B3 LabelFrame "Доступные снимки в папке:" + [🔄 Обновить список]                           gui.py:12090
   до 12 строк: "📦 <файл>" | "<size> KB" | "<YYYY-MM-DD HH:MM:SS>" | [⚡ Восстановить]
   пусто: t("empty_backups_list")
B4 LabelFrame "⚠️ Опасная зона: Заводской сброс" (красная) + t("danger_desc")             gui.py:12107
   [🗑️ Полная очистка / Заводской сброс]
```

### 1.4 Вкладка "🛡️ WSL Изоляция" (`_build_wsl_isolation_tab` gui.py:12296, wsl-proxy-isolation\)
Заголовок t("wsl_title") "Сетевая изоляция WSL2 (Ограничение на сокет 1015)", подзаголовок t("wsl_subtitle").
Часть текстов захардкожена по-русски без i18n (помечено `(хардкод)`).
```
W1 LabelFrame "Состояние и параметры сетевого контура" (хардкод)                               gui.py:12318
   Строка 1: "Статус WSL:" wsl_status_lbl  | "Тюрьма ядра Linux:" wsl_kernel_lbl                gui.py:12321
   Строка 2: "Порт SOCKS5 прокси:" [Entry, по умолчанию "1015", НЕ сохраняется]                 gui.py:12333
             "Доступность сокета:" wsl_port_status_lbl  [Взять активный порт прокси] (хардкод)
   Строка 3: "Делегирование DNS:" wsl_dns_lbl | "Утечка прямого IP:" wsl_leak_lbl               gui.py:12353
W2 Кнопки: [🚀 Применить изоляцию] [🧪 Провести аудит и тест утечек] [🌐 Снять изоляцию (Direct IP)] [🔄 Обновить статус]   gui.py:12365
W3 "Журнал аудита изоляции и сетевых проверок:" (хардкод) + [Очистить журнал]                  gui.py:12398
   ScrolledText 13 строк, теги SUCCESS/ERROR/WARN/STEP/INFO/TIMESTAMP (цвета)
```
Значения статусов (хардкод): статус WSL "Проверка..." / "Модуль не найден" / "Не установлен" / "OK (<distro>)";
ядро "Н/Д" / "🟢 Активна (nftables)" / "⚪ Отключена (Direct IP)"; сокет "🟢 Доступен (N ms)" / "🔴 Закрыт (Offline)";
DNS "🟢 Защищен (socks5h)" / "⚠ Не защищен"; утечка "✕ ОБНАРУЖЕНА УТЕЧКА!" / "🛡️ Заблокировано (Zero Leaks)".

### 1.5 Вкладка "🌐 Локализация" (`_build_localization_tab` gui.py:12571, i18n.py)
```
t("loc_title") "🌐 Язык / Localization", t("loc_desc")
L1 (o) t("lang_en") "🇬🇧 English (По умолчанию)"   value "en"
   (o) t("lang_ru") "🇷🇺 Русский (Исходный)"       value "ru"      -> language
```

### 1.6 Вкладка "⬆ Обновление" (`_build_update_tab` gui.py:12603, updater.py)
```
t("upd_title") "Обновление", t("upd_desc")
U1 карточка: upd_current_lbl "Установлена версия: {version}"
             upd_latest_lbl  "Последний релиз: {version} (проверено в {HH:MM})"  ("—" до проверки)
             upd_status_lbl  upd_not_checked / upd_checking / upd_up_to_date / upd_available / upd_error / upd_downloading {pct} / upd_failed / upd_restarting
   upd_tab_btn: серая "Проверить обновления" (t btn_check_updates) ИЛИ фиолетовая "⬆ Обновить версию" когда релиз есть
```

### 1.7 Трей (`_build_tray_menu` gui.py:13608, pystray; есть только при HAS_TRAY)
```
Иконка: make_tray_icon(gray|green|yellow|red), title t("tray_running"|"tray_starting"|"tray_stopped")   update_tray_icon 13791
Меню:
  "Показать окно" (t tray_show)  default=True (клик по иконке)               -> _show_from_tray 14006
  "🎛 Моды" > по пункту на включённый мод "<icon> <title>"  (скрыт без модов)   -> open_mod(id)
  ───
  [v] "🚀 Запуск вместе с системой"  (enabled = autostart.is_supported())    launch_at_startup
  [v] "📥 Запуск в трее"                                                     start_minimized_tray
  ───
  "🔄 RestartServices"                                                       -> execute_restart_services()
  "✈️ Restart TelegramProxy"                                                 -> restart_single_service("telegram")
  [v] "🐧 Сторож WSL (автовосстановление): <off|ok|idle|...|recovering>"      wsl_watchdog_enabled
  "⚙️ Настройки RestartServices" >
      [v] "🐧 Restart WSL" / [v] "💼 Restart WorkProxy" / [v] "⚙️ Restart SystemProxy" / [v] "✈️ Restart TelegramProxy"
  ───
  "Выход" (t tray_exit)                                                      -> _exit 14038
```
`tray_widget.py` (запуск через tray.bat) - отдельное старое приложение трея для одного main.py-прокси (свой
pystray, свой процесс, читает config.json и settings restart-флаги, `wsl --shutdown`). С основным окном не связан,
в веб-вид не переносится (см. 9.12).

---

## 2. Элементы: поведение, ключи, валидация, побочные эффекты

### 2.1 Главное окно
| Элемент | Действие | Ключ / состояние | Применение / побочные эффекты | Код |
|---|---|---|---|---|
| Заголовок окна | `t("app_title")`, перевыставляется при смене языка | - | - | 6205, 12767 |
| Размер окна | старт: `window_size_dip` [w,h] в DIP, иначе пресет compact, ограничение MIN_SIZE 520×560 и экраном; сохраняется через 1.5 с после ресайза, только в state normal | `window_size_dip` (нет в DEFAULT) | Tk-only | 9532-9608 |
| Пропорции | `wm_aspect` в диапазоне 0.45..2.6 | `window_aspect_lock` (нет в DEFAULT, default True) | хост, сразу через чекбокс O1 | 9554, responsive.py:49 |
| Раскладка | classify(w,h): <700 mini; <900 и h>=w snap; <1100 compact; <1440 standard; иначе wide; `_relayout` debounce 60 мс сокращает подписи (полные -> короткие -> значки) | - | Tk-only | responsive.py:52, 9780, 9687 |
| Порядок вкладок | перетаскивание (tab_drag.NotebookReorder), сохраняется список ключей; при старте `_restore_tab_order` | `nav_tab_order` (нет в DEFAULT) ["overview","mods","proxies","options","backup","wsl","localization","update"]; `mods_tab_order` ["mod:<id>",...] | рестарт (порядок восстанавливается при построении) | 6510-6534, 6536-6557, gui.py:103-104 |
| Отложенное построение | вкладки 3-8 создаются пустыми; builder запускается при первом открытии (`_on_nav_tab_changed` -> `_ensure_tab_built`); `_build_next_deferred_tab` ждёт, пока идёт волна старта прокси (+8 с тишины, TAB_BUILD_QUIET_MS) | - | Tk-only; в вебе не нужно | 6475-6505, 6620-6650, 6748-6774, gui.py:463 |
| count_label | `count_summary` по `_scope_instances()` (WorkSpace) - total / running; батч через after_idle | - | - | 13134-13167 |
| RestartServices (кнопка) | перезапуск отмеченных сервисов; ничего не отмечено -> messagebox "Выберите хотя бы один сервис" | Tk-переменные restart_*_var (НЕ settings.json в момент запуска) | WSL (`restart_wsl` 770 -> vless2socks/wsl_restart.py:53: terminate distro, shutdown, wake), рестарт всех WorkProxy/SystemProxy/TelegramProxy узлов параллельно, ожидание до 45 с, sync Telegram-диспетчера, HUD-окно, затем EVENT services_restarted модам; кнопка "⏳ Перезапуск..." -> "✅ <итог>" 2.5 с | 13373-13529, 13587-13606 |
| ▼ меню RestartServices | 4 флага + клик по метке = перезапуск только этого сервиса (`restart_single_service`, отказ если кнопка disabled); закрывается кликом вне, Unmap, Deactivate, сменой state | `restart_wsl`, `restart_work_proxy`, `restart_system_proxy` (DEFAULT True), `restart_telegram_proxy` (нет в DEFAULT, True) - пишутся все 4 разом `set_restart_services_flags` | хост (Tk vars) | 13170-13371, settings_manager.py:212-234 |
| ⟳ refresh UI | `_refresh_views`: стиль ⇅, refresh_overview, REFRESH модам (debounce 300 мс), route lock узлов; лог "⟳ [UI] refreshed" | - | прокси не перезапускаются | 6356, 8667 |
| ⬆ Обновить версию | `start_update` (см. 2.6) | - | | 12703 |
| Закрытие окна (✕) | `_hide_to_tray`: закрыть меню RestartServices, withdraw (если есть трей), иначе `_exit` | - | | 6228, 13817 |
| Старт в трее | при старте `if HAS_TRAY and get_setting("start_minimized_tray", True)` -> через 100 мс в трей | `start_minimized_tray` | рестарт | 6295-6296 |
| Горячие клавиши | Ctrl+1..Ctrl+5 = пресеты раскладки (bind_all: срабатывают и в полях ввода); Esc - закрыть меню Watcher (overview); колесо мыши - прокрутка canvas вкладок; Space - OrangeCheckbox; Esc в диалогах - закрыть | - | | 9551-9552, 9489, 5886 |
| Тема | одна тёмная: палитра `C` (Catppuccin Mocha, gui.py:219-240) + `MAC` (macui.py:22); метки check/radio в меню оранжевые MENU_CHECK_COLOR; переключателя темы нет | - | | |
| Один экземпляр | `_acquire_instance_lock` (msvcrt lock); второй запуск шлёт IPC:SHOW и выходит, иначе окно-уведомление 1.2 с | - | | 14446, 14523-14531 |
| Выход | `_exit`: стоп PowerWatcher, IPC-сервера, WSL-watchdog, HUD; save_all; withdraw; убить все деревья прокси разом + free_ports, удалить runtime xray-config; ждать до 8 с; стоп трея; destroy | - | все прокси останавливаются | 14038-14145 |
| Пробуждение ПК | PowerBroadcastWatcher -> через 2.5 с `_perform_power_recovery`: пересоздать трей, рестарт работающих прокси | - | | 13967-14004 |

### 2.2 Вкладка Опции
| # | Элемент | Ключ | Тип / default | Валидация | Применение / побочные эффекты | Код |
|---|---|---|---|---|---|---|
| O1a | Кнопки пресетов | - | - | - | `apply_layout_preset(key)`: из zoomed/iconic в normal, geometry по пресету, ужатому до экрана-40 | 9566, responsive.py:65 |
| O1b | Удерживать пропорции | `window_aspect_lock` (нет в DEFAULT) | bool / True | - | хост: `_apply_aspect_lock` сразу | 11643-11650 |
| O2 | SystemProfile - закрепить сверху | `sp_pin_top` (SP_PIN_TOP_KEY gui.py:408) | bool / True | - | хост: лог "🖼 [View]...", `refresh_overview()` | 11663, 11447 |
| O3a | Перенести On-Bridge на цепочки… | - | действие | план `onbridge_migrate.plan` | диалог `onbridge_dialog.MigrateDialog` с планом -> `_onbridge_migrate`: бэкап instances.json + settings.json (onbridge_migrate.backup), migrate, save_all, settings "chains", REFRESH моду chains; ничего не перезапускает. Есть IPC:ONBRIDGE_MIGRATE [--dry-run] | 7943-8000, 8002 |
| O3b | Цепочки SP без RU/BY IP | `sp_chain_geo_block` | bool / True (`is not False`) | выключение - только после askyesno "Разрешить российские и белорусские IP?" (default "no"); Нет -> галочка обратно | хост: set_setting, лог 🛡, `_onbridge_refresh_mod` (REFRESH на control-порт мода chains в фоне; мод не отвечает -> лог) | 7697-7718 |
| O4 | Стартовый порт | `proxy_start_port` (subscriptions.START_PORT_KEY) | int / 1080 | `parse_start_port`: целое 1024..55535 (MAX = 65535-10000, т.к. HTTP-порт +10000); ошибка -> красная "Введите число 1024–55535" | сразу (читается при добавлении прокси/подписки); сохраняется только по кнопке или Enter; статус "✅ Сохранено: N" | 11691-11717, 11454, subscriptions.py:26-70 |
| O5 | Принудительное подключение | `force_port_takeover` | bool / True | - | сразу: при старте прокси убивает процессы, занявшие SOCKS/HTTP порт | 11722-11733, 3097, 3215 |
| O6 | Запуск вместе с системой | `launch_at_startup` (autostart.SETTING_KEY) | bool / False | disabled если нет winreg | хост+реестр: `autostart.set_enabled` -> settings + `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\vless2socks` = `"<exe>"` или `"<venv pythonw>" "<APP_DIR>\gui.py"`; без админа; при изолированном запуске (V2S_IPC_PORT задан) реестр не трогается; ошибка -> лог "Не удалось изменить автозапуск Windows."; синхронизирует трей. При каждом старте хоста `sync_from_settings` | 11739-11753, 13686, autostart.py:33-95, 6289-6292 |
| O7 | Запускать в Трее | `start_minimized_tray` | bool / DEFAULT False, но окно читает с default True | - | рестарт (действует при следующем старте); синхронизирует трей | 11758-11770, 13696, 6295 |
| O8 | Интервалы переподключения | `reconnect_intervals` | str "10, 15, 30, 60, 120, 180, 30" | НЕТ: пишется сырой текст на каждый KeyRelease; при чтении `parse_reconnect_intervals` берёт целые >0, пусто -> дефолт | сразу (Watcher/реконнект читают при каждой попытке) | 11794-11813, settings_manager.py:85, gui.py:1313, proxy_watcher.py:316 |
| O8r | ↺ Сбросить по умолчанию | `reconnect_intervals` | - | - | поле и ключ = DEFAULT_RECONNECT_INTERVALS | 11810-11814 |
| O9 | Серверов VLESS / AmneziaWG | `auto_rotation_vless_count`, `auto_rotation_awg_count` (нет в DEFAULT) | int / 15 и 5 | пишется только если текст - цифры; `clamp_count` 0..200 | сразу (авто-ротация Watcher читает на тике); включение самой авто-ротации - меню Watcher на Обзоре (`auto_rotation_enabled`, группа overview) | 11835-11850, auto_rotation.py:42-98 |
| O10 | Порт TelegramProxy | `telegram_proxy_port` (нет в DEFAULT) | int / 9910 | целое 1024..65535 (TG_PORT_MIN gui.py:466); порт не свой и занят (`is_port_free`) -> "⚠️ Порт N занят"; применяется после паузы ввода 800 мс, Enter, KP_Enter, FocusOut | хост: set_setting, "⏳ Применяю N…", фоном `disp.set_listen_port(port)` перезапускает listener диспетчера -> "✅ Применено"/"⚠️ Не удалось открыть порт", `watcher_refresh` | 11869-11930, 10798-10845 |
| O10r | ↺ Сбросить на 9910 | `telegram_proxy_port` | - | - | apply_telegram_port(9910) | 11906-11910 |
| O10l | Copy Telegram Proxy Link | - | - | - | `tg://socks?server=127.0.0.1&port=<порт>` в буфер обмена + messagebox "Ссылка для Telegram скопирована..." | 11177-11192, vless2socks/telegram_proxy.py:66 |

Ключи settings.json этой группы без UI во вкладке (для полноты; часть меняется в трее/меню):
`autostart_proxies` (True, читает proxy_watcher.py:109), `auto_reconnect`/`force_restart` (True; UI удалён,
`_on_options_auto_reconnect_toggled` 11468 - мёртвый код), `status_poll_interval_s` (5 с, границы 2..600, STATUS_POLL_MIN/MAX
gui.py:471-474), `telegram_proxy_port_migrated` (однократная миграция 1373->9910, settings_manager.py:242),
`wsl_watchdog_enabled` (трей), `wsl_watchdog_auto_recover` (True), `wsl_watchdog_recover_gui` (False) - только при
старте (gui.py:6265-6267, рестарт), `awg_bind_interface` (""), `vendor_desktop_shortcuts` (мод profiles),
`system_proxy`/`work_proxy`/`System_Proxy`/`Work_Proxy` (цели SystemProxy/WorkProxy).
Ключи модов, которые меняются не во вкладке Опции, а в ⚙ окна Цепочек / ⚙ ряда модов / ⚙ раздела Приложения
(18-19.11.2026; таблица - api_settings.md, раздел "Цепочки и Приложения: ключи settings.json вне /options"):
`parallel_nodes` (True, "Резервный узел"), `reserve2` (`{enabled, default_all}`, оба False, "Резервный узел 2" - только
при `parallel_nodes`), `donor_nodes` (True, "Донор прокси вне очереди"), `apps_chain_clone` (False, дубль цепочки
для приложения; в вебе - инверсией "Подключать к цепочке без дубля"), `chains_speed_preset` ("max"; пресет скорости
проверок цепочек max / fast / eco / min - слайдер в ⚙ окна Цепочек, 19.11.2026; неизвестное значение = "max").

### 2.3 Вкладка Бэкап
| # | Элемент | Ключ / файл | Валидация | Поведение / побочные эффекты | Код |
|---|---|---|---|---|---|
| B1a | Поле пароля | `.env` BACKUP_PASSWORD=..., иначе `backup_password` в settings.json | - | предзаполняется `load_backup_password()` открытым текстом (маска •); каждая клавиша пересчитывает отпечаток (SHA-256 hex[:16] группами по 4, upper) | 11972-11980, 12005, 12235, backup_manager.py:97-120 |
| B1b | 👁️ / 🙈 | - | - | показать/скрыть пароль | 12226 |
| B1c | 💾 Сохранить пароль | `.env` + `backup_password` | пусто -> warning "Введите пароль перед сохранением" | `save_backup_password`: переписать/добавить строку `BACKUP_PASSWORD="<pwd>"` в .env (без экранирования кавычек) И set_setting("backup_password") - пароль лежит открытым текстом в двух файлах | 12240-12247, backup_manager.py:123-150 |
| B2a | Папка (Entry) | `backup_dir` (default ~/Documents/VlessBackups) | - | ручной ввод НЕ сохраняется в settings, но используется экспортом/списком/восстановлением этой сессии; `get_backup_dir` создаёт папку (mkdir) | 12016-12025, backup_manager.py:52 |
| B2b | 📁 Обзор... | `backup_dir` | - | `filedialog.askdirectory` -> set_backup_dir, перерисовать список | 12122-12129 |
| B2c | Автоматический бэкап | `auto_backup_enabled` | bool / False | сразу (проверяется каждые 4 с в `_poll_loop`) | 12036-12043, 14228-14243 |
| B2d | Интервал (часов) | `backup_interval_hours` | НЕТ: сырой текст на каждую клавишу, пусто -> "24" (строка!); при чтении float, ошибка -> 24, минимум 60 с | сразу | 12052-12060, backup_manager.py:338-345 |
| B2e | Последний бэкап | `last_backup_time` "YYYY-MM-DD HH:MM:SS" / "-" | только чтение | пишет export_encrypted_backup | 12062-12067 |
| B2f | Экспортировать снимок (.hbak) | - | нет пароля в поле -> askstring | `save_all()`, `export_encrypted_backup(pwd, dir из поля)`: zip(instances.json, config.json, settings.json, .env, ip_history.json, файлы модов из manifest backup_files, manifest.json) -> AES-256-GCM, PBKDF2-SHA256 600 000, файл `vless2socks_backup_YYYYMMDD_HHMMSS.hbak`; ставит last_backup_time; messagebox с путём | 12249-12266, backup_manager.py:177-257 |
| B2g | Выбрать и восстановить (.hbak) | - | askopenfilename *.hbak | -> `_restore_specific_backup` | 12268-12278 |
| B3a | Список снимков | - | - | `list_backups_in_dir(поле)`: *.hbak, сорт. по mtime desc, показываются 12 | 12131-12173, backup_manager.py:68 |
| B3b | 🔄 Обновить список | - | - | перерисовка | 12095 |
| B3c | ⚡ Восстановить | - | нет пароля -> askstring | `restore_encrypted_backup`: проверка заголовка HBAK\x01, расшифровка, извлечение instances.json, config.json, settings.json, файлов модов (защита zip-slip), ip_history.json; затем хост: `stop_all()`, `_load_saved_data()`, синхронизация чекбоксов, `autostart.sync_from_settings()` (реестр!), трей, `telegram_proxy_port_migrated=True` + apply_telegram_port, смена языка если другой, перерисовки, EVENT backup_restored модам; messagebox "Загружено N"; ошибка -> "Не удалось расшифровать..." | 12175-12224, backup_manager.py:260-325 |
| B4 | Полная очистка / Заводской сброс | - | ОДНО подтверждение askyesno t("danger_confirm_1") (danger_confirm_2 "введите DELETE" не используется) | `wipe_all_sensitive_data(stop_all)`: стоп всех прокси, удалить .instance_*.json, instances.json = один "System Proxy" 127.0.0.1:1015, config.json = он же, пароль бэкапа = "" (.env и settings); перезагрузка данных и вкладок | 12280-12293, backup_manager.py:363-409 |
| фон | Автобэкап | - | - | `_poll_loop` каждые 4 с в потоке: `check_and_run_auto_backup` (вкл., есть пароль, интервал прошёл) -> экспорт в `backup_dir` из settings; по успеху `_on_auto_backup_done` обновляет список/метку | 14234-14243, 14347, backup_manager.py:328 |

### 2.4 Вкладка WSL-изоляция
Модуль: импорт `wsl_detector`, `firewall_isolate`, `isolation_tester` (gui.py:91-96, HAS_WSL_ISO). Все действия -
фоновые потоки; ни один ключ settings не пишется; порт хранится только в Entry (default "1015").

| # | Элемент | Поведение / побочные эффекты | Код |
|---|---|---|---|
| W-статус | `_wsl_refresh_status` (при построении вкладки, по кнопке, после apply/audit/remove) | `wsl_detector.is_wsl_installed`, `get_active_distro` (default -> running -> первый), `check_wsl_isolation_active`: `wsl.exe -d <distro> -u root -e bash -c "nft list table inet herdr_filter"` (+ iptables HERDR_ISOLATE). **Будит/стартует дистрибутив WSL** (wsl -d ... -e). Затем TCP-проверка 127.0.0.1:<порт> 0.3 с | 12454-12493, firewall_isolate.py:38-67 |
| W-порт | Взять активный порт прокси | первый процесс-прокси `inst.process.poll() is None` -> `inst.port` -> Entry, лог, refresh; нет -> messagebox "Нет активных запущенных прокси..." (см. 9.6 - вероятная ошибка атрибута) | 12441-12452 |
| W-apply | 🚀 Применить изоляцию | порт int, иначе "Некорректный номер порта."; `firewall_isolate.apply_wsl_isolation(port)`: под root в WSL nftables-таблица `inet herdr_filter` (reject 127.0.0.1:2080, accept lo, reject всё) или fallback iptables/ip6tables; `/etc/profile.d/herdr_claude_env.sh` (HTTP(S)_PROXY http://127.0.0.1:<port+10000>, ALL_PROXY socks5h://127.0.0.1:<port>); persistent: `/etc/nftables.conf`, `/etc/environment`, `/etc/bash.bashrc`, `/usr/local/bin/herdr_boot_isolation.sh`, `[boot]` в `/etc/wsl.conf` (`systemd=true`!); затем `remove_windows_firewall_rule` (PowerShell Remove-NetFirewallRule 'Claude Node Isolate', без админа молча не удаляет). Результат - лог + messagebox | 12495-12517, firewall_isolate.py:90-284 |
| W-audit | 🧪 Аудит и тест утечек | `isolation_tester.run_isolation_audit(127.0.0.1, port, log)`: TCP к :port и :port+10000; состояние ядра и env; изнутри WSL `curl --noproxy '*' https://ifconfig.me` (прямой выход), через socks5h к ifconfig.me, через HTTP CONNECT к api.anthropic.com, обход :2080; вердикт LEAK/ISOLATED/LOCKDOWN/PARTIAL/DIRECT; обновляет метки DNS и утечки. **Сетевые запросы наружу** | 12519-12550, isolation_tester.py:64-204 |
| W-remove | 🌐 Снять изоляцию | askyesno t("wsl_msg_confirm_remove"); `remove_wsl_isolation()` БЕЗ full_clean: удаляет таблицу/цепочки и /etc/profile.d/herdr_claude_env.sh, но оставляет /etc/nftables.conf, boot-скрипт и строку в wsl.conf - после перезапуска WSL изоляция вернётся (см. 9.7) | 12552-12569, firewall_isolate.py:287-311 |
| W-refresh | 🔄 Обновить статус | как W-статус | 12391 |
| W-log | Журнал | `_wsl_log(level,msg)` из любых потоков; КРОМЕ проверок сюда же идёт КАЖДАЯ строка `_log` хоста (уровень INFO) - фактически общий журнал приложения; Очистить - delete | 12426-12439, 13577-13580 |

### 2.5 Вкладка Локализация
| Элемент | Ключ | Поведение | Код |
|---|---|---|---|
| Радио en/ru | `language` ("en" default; неизвестный код -> "en") | after_idle `_apply_language`: save_language_preference, заголовок окна, тексты вкладок, ПЕРЕСТРОЙКА уже построенных вкладок (Обзор, Прокси, Опции, ...; непостроенные построятся на новом языке), ряд модов, счётчик, RestartServices, `_rows_cache=None`, relayout, меню трея. Хардкод-тексты WSL не переводятся | 12571-12601, 12759-12796, i18n.py:1627-1669 |

i18n: `TRANSLATIONS = {"en": {...}, "ru": {...}}` (i18n.py:13, 819); `t(key, **kw)` - текущий язык, иначе en, иначе
сам ключ; `_CURRENT_LANGUAGE` модульный (в процессе хоста). Моды переводятся своими texts.py.

### 2.6 Вкладка Обновление (updater.py)
| Элемент | Поведение / побочные эффекты | Код |
|---|---|---|
| Фоновая проверка | первая через 30 с (UPDATE_FIRST_CHECK_MS), потом каждые 15 мин (`updater.CHECK_INTERVAL_S`) | 6286, 12629, gui.py:427-428 |
| Проверить обновления | `check_updates_now`: не во время проверки/скачивания; `updater.check(proxies)`: GET `https://api.github.com/repos/captainmaclay/vless2socks/releases/latest` напрямую, затем через HTTP-инбаунды до 3 работающих прокси (SystemProxy первым, `_subscription_fallback_proxies` 12942); релиз без ассета vless2socks.exe игнорируется; 404 = релизов нет. **Сеть** | 12634-12662, updater.py:116-148 |
| Обновить версию (вкладка/шапка) | не FROZEN: askyesno upd_source_tree -> открыть страницу релиза в браузере; FROZEN: askyesno upd_confirm -> скачать exe в `runtime/update/vless2socks-<ver>.exe` (.part, проверка размера и SHA-256 из заметок "SHA-256 exe: <hex>"), прогресс по 5 %; `launch_swap`: bat ждёт PID, old -> .exe.old, новый на место, старт; затем `_exit` через 300 мс (**все прокси останавливаются, процесс хоста завершается**). Ошибка -> messagebox upd_failed | 12703-12757, updater.py:151-245 |
| mod_update.py | к окну не относится: уведомление "код обновлён" внутри окон модов carries_traffic + `mod_host --mod-restart <id>`; в gui.py не используется | mod_update.py:1-100 |

### 2.7 Трей
| Пункт | Ключ | Поведение / нюансы | Код |
|---|---|---|---|
| Показать окно | - | after(0, `_do_show`): deiconify, ShowWindow SW_RESTORE + SetForegroundWindow, lift, topmost on/off, focus_force | 14006-14033 |
| Моды > X | - | `open_mod(id)` (группа mods) | 13748-13757 |
| Запуск вместе с системой | `launch_at_startup` | инверсия settings -> `_set_launch_at_startup` (реестр) | 13704 |
| Запуск в трее | `start_minimized_tray` | инверсия settings (checked читает default False, а старт - default True) | 13708, 13622 |
| RestartServices | - | `execute_restart_services()` по Tk-флагам | 13678 |
| Restart TelegramProxy | - | `restart_single_service("telegram")` | 13682 |
| Сторож WSL | `wsl_watchdog_enabled` | set_setting + `wsl_watchdog.set_enabled`; подпись динамическая: off / ok / idle / unavailable / low_memory / service_hung / distro_hung / gui_down / recovering | 13727-13739, vless2socks/wsl_watchdog.py:31-38 |
| Настройки RestartServices > 4 флага | `restart_*` | инверсия settings + `.set()` Tk-переменной ПРЯМО ИЗ ПОТОКА pystray (не через after) | 13712-13718, 13767-13789 |
| Выход | - | after(0, `_exit`) | 14035 |
| Иконка | - | green: есть running+healthy (title "vless2socks — N работает"), yellow: только running ("запускается..."), red: ничего; меняется только при изменении | 13791-13815 |
| Уведомления | - | `_tray_notify` (balloon до 250 симв.): алерты WSL-watchdog, мод не отвечает/выключен | 13759 |

---

## 3. Контекстные меню и диалоги

| Где | Пункты / содержание | Условия / подтверждения | Код |
|---|---|---|---|
| ▼ RestartServices | см. 1.1; клик по метке - перезапуск одного сервиса без подтверждения | закрывается кликом вне, сворачиванием, потерей фокуса | 13177-13352 |
| RestartServices без флагов | messagebox info "Выберите хотя бы один сервис для перезапуска." | | 13389-13395 |
| RestartHUDWindow | лог строк `_log`, статус, 📌 (не закрывать), ✕; автозакрытие 20 с после завершения | | 5940-6150 |
| Поля Entry (интервалы, TG-порт, папка бэкапа) | контекстное меню буфера `attach_clipboard_and_context_menu` (Вырезать/Копировать/Вставить...) | | entry_clipboard.py |
| On-Bridge перенос | `onbridge_dialog.MigrateDialog`: план (sid/имя, действие chain/skip, причина), Подтвердить/Отмена | план пуст -> лог "нечего переносить" | 7943 |
| Гео-блок выкл. | askyesno warning "Разрешить российские и белорусские IP?" (default Нет) | только при выключении | 7700 |
| Копия TG-ссылки | messagebox info с url | | 11177 |
| Бэкап | askstring "Пароль:" (show •) при пустом поле - экспорт и восстановление; askdirectory; askopenfilename (*.hbak / *.*); info/error с результатом; warning пустого пароля; info "Мастер-пароль успешно сохранён!" | | 12122-12293 |
| Заводской сброс | askyesno t("danger_confirm_1") -> info t("danger_wiped_msg") | одно подтверждение | 12280 |
| WSL | error "Некорректный номер порта."; info wsl_msg_applied / error "Ошибка применения правил изоляции."; askyesno wsl_msg_confirm_remove -> info wsl_msg_removed; info "Нет активных запущенных прокси..." | | 12441-12569 |
| Обновление | askyesno upd_source_tree (не frozen) / upd_confirm (frozen); error upd_failed | | 12703-12752 |
| Второй экземпляр | окно-уведомление 1.2 с (`_show_already_running_notice`) | если IPC:SHOW не ответил | 14408 |

---

## 4. Фоновое поведение
| Что | Период / событие | Эффект | Код |
|---|---|---|---|
| `_drain_ui_queue` | 20 мс | очередь after() из рабочих потоков в Tk | 13540, gui.py:213 |
| `_poll_loop` | 4 с | статус-свип (свой каданс `status_poll_interval_s`=5 с, границы 2..600 с), автобэкап, топология, keep_fresh upkeep | 14228-14253 |
| Обновления | 30 с после старта, потом 15 мин | check -> шапка/вкладка, лог "⬆ [Update] vX is out" один раз на версию | 12629 |
| Watcher initial start | 500 мс после старта | старт наблюдаемых прокси (overview) | 6283 |
| Старт в трей | 100 мс | `_hide_to_tray` | 6296 |
| autostart.sync_from_settings | старт и восстановление бэкапа | запись/удаление Run-ключа | 6289, 12193 |
| WSL watchdog | свой поток | probe `wsl --list`, восстановление (terminate/shutdown), алерты в трей, `on_change` -> меню трея | 6264-6273, vless2socks/wsl_watchdog.py |
| PowerWatcher | пробуждение | 2.5 с -> пересоздать трей, рестарт прокси | 13967 |
| Меню RestartServices | 150 мс / 1 с | закрытие при не-normal окне; обновление подписи TelegramProxy | 13302, 13315 |
| Ресайз | 60 мс / 1.5 с | relayout / сохранить window_size_dip | 9583 |
| IPC-сервер | постоянно | см. req_ipc.md | 6256-6263 |
| Иконка трея / счётчик | на каждое изменение состояния прокси | update_tray_icon -> _update_header_stats | 13791 |
| Изменения settings.json извне | НЕ отслеживаются окном: Tk-переменные (чекбоксы, флаги RestartServices, TG-порт, язык) читаются один раз при построении вкладки | | |

---

## 5. Источники данных и действия; что есть в IPC, чего нет

| Данные / действие | Модель (файл:строка) | Есть в IPC хоста | Нужно |
|---|---|---|---|
| Значения опций | settings_manager.get_setting / load_settings (settings_manager.py:138-182), subscriptions.get_start_port (50), auto_rotation.get_count (91), get_telegram_proxy_port (260), i18n.load_language_preference (1627) | нет (бэкенд читает settings.json сам) | - |
| Запись "сразу"-опций (force_port_takeover, reconnect_intervals, proxy_start_port, auto_rotation_*, auto_backup_*, backup_dir) | settings_manager.set_setting, subscriptions.set_start_port, auto_rotation.set_count, backup_manager.set_backup_dir | нет | бэкенд пишет сам + IPC:REFRESH; но открытая Tk-вкладка покажет старое значение до пересборки (9.3) |
| Запись "хост"-опций: language, telegram_proxy_port, sp_pin_top, sp_chain_geo_block, window_aspect_lock, restart_* флаги, launch_at_startup, start_minimized_tray, wsl_watchdog_enabled | `_apply_language` 12759, `apply_telegram_port` 10798, `_on_pin_top_toggled` 11447, `_on_chains_geo_block_toggled` 7700, `_apply_aspect_lock` 9554, `_on_restart_flags_changed` 13365, `_set_launch_at_startup` 13686, `_set_start_minimized_tray` 13696, `_tray_toggle_wsl_watchdog` 13727 | НЕТ | **новая IPC:SETTINGS_APPLY** (req_ipc.md 4.1) |
| Перенос On-Bridge (план / выполнить) | `_onbridge_migrate(dry_run)` 7954 | ДА: IPC:ONBRIDGE_MIGRATE [--dry-run] | - |
| TG-ссылка | telegram_proxy.build_tg_socks_url (telegram_proxy.py:66) | нет | бэкенд строит сам по telegram_proxy_port |
| Состояние шапки (версия, счётчики, WorkSpace, есть ли обновление, занят ли RestartServices, сторож WSL, скрыто ли окно) | `_update_header_stats_now` 13150, `update_available` 12664, `_restart_services_busy`, `wsl_watchdog.get_state` | частично: NODE_LIST (узлы -> счётчики), MOD_HELLO (версия) | **новая IPC:APP_STATE** |
| RestartServices по флагам | `execute_restart_services()` 13373 | частично: SERVICES_RESTART <один сервис> | **расширить SERVICES_RESTART** (`checked` / список) |
| Флаги RestartServices | `set_restart_services_flags` (settings_manager.py:222) | нет | через SETTINGS_APPLY (иначе Tk vars устаревают) |
| Обновить интерфейс | `_refresh_views` 8667 | ДА: REFRESH | - |
| Показать окно / скрыть / выйти | `_do_show` 14009, `_hide_to_tray` 13817, `_exit` 14038 | SHOW - да; HIDE/EXIT - нет | **новые IPC:APP_HIDE, APP_EXIT** |
| Журнал хоста (`_log`) | `_log` 13556 (только print + HUD + WSL-виджет, без кольцевого буфера) | нет | **новая IPC:LOG_TAIL** (нужен буфер в хосте) |
| Пароль бэкапа, отпечаток | backup_manager.load_backup_password 105, compute_password_fingerprint 97, save_backup_password 123 | нет | бэкенд сам (файлы .env/settings) |
| Список снимков | list_backups_in_dir 68 | нет | бэкенд сам |
| Экспорт | `save_all` 13128 + export_encrypted_backup 226 | нет | **новая IPC:BACKUP_EXPORT** (хост сначала сохраняет instances.json из памяти) или IPC:SAVE_ALL + экспорт бэкендом |
| Восстановление | `_restore_specific_backup` 12175 | нет | **новая IPC:BACKUP_RESTORE** (только хост: stop_all + перезагрузка памяти; иначе save_all хоста затрёт восстановленный instances.json) |
| Заводской сброс | `_danger_wipe_all` 12280 | нет | **новая IPC:FACTORY_RESET** |
| Автобэкап выполнен | `_on_auto_backup_done` 14347 | нет | бэкенд смотрит last_backup_time / mtime в папке |
| WSL статус / применить / аудит / снять | wsl_detector, firewall_isolate.apply_wsl_isolation 191 / remove_wsl_isolation 287, isolation_tester.run_isolation_audit 64 | нет | бэкенд вызывает модули сам (состояния хоста не трогают); активный порт - из NODE_LIST |
| Язык | i18n.save_language_preference 1638 | нет | через SETTINGS_APPLY (хост перестраивает окно) |
| Обновление: состояние / проверка / старт | updater.check 139, `_on_update_result` 12649, `start_update` 12703 | нет | **новые IPC:UPDATE_STATE, UPDATE_CHECK, UPDATE_START** (свап exe и выход - только в процессе хоста) |
| Трей: пункты | `_build_tray_menu` 13608 | нет | значения - settings; действия - через SETTINGS_APPLY / SERVICES_RESTART / SHOW / APP_EXIT |
| Порядок вкладок | `nav_tab_order`, `mods_tab_order` | нет | веб хранит свой ключ (9.9) |

---

## 6. Предлагаемые эндпоинты API (`/api/main/...`) и SSE

Общие правила как у цепочек: ошибки `{detail}`; 409 - отказ модели (русская причина), 422 - плохой ввод,
503 - хост не отвечает (live); в sandbox все побочные эффекты - моки с `"mock": true`.
Ответ каждого PATCH - актуальный объект раздела + `applied: {key: "now"|"host"|"restart"}`.

### 6.1 app (оболочка, шапка)
| Метод | Путь | Тело | Ответ / действие |
|---|---|---|---|
| GET | /api/main/app/state | | `{title, version, lang, mode, sandbox, host_up, counts:{total,running,healthy,scope}, workspace:{id,name}|null, update:{available,version}|null, services:{busy, flags:{wsl,work,system,telegram}}, watchdog:{enabled,status,recovering}, tray:{supported}, frozen}` (live: IPC:APP_STATE, fallback NODE_LIST + settings) |
| POST | /api/main/app/refresh | | IPC:REFRESH -> `{ok}` |
| POST | /api/main/app/show | | IPC:SHOW (показать Tk-окно) |
| POST | /api/main/app/hide | | IPC:APP_HIDE |
| POST | /api/main/app/exit | `{confirm:true}` | IPC:APP_EXIT (остановит все прокси); без confirm 422 |
| GET / PUT | /api/main/app/nav_order | `{order:[key]}` | порядок вкладок веб-оболочки (ключ см. 9.9) |
| GET / PUT | /api/main/app/services/flags | `{wsl?,work?,system?,telegram?}` | флаги RestartServices (SETTINGS_APPLY) |
| POST | /api/main/app/services/restart | `{only?: "wsl"|"work"|"system"|"telegram"}` | без only - по флагам (SERVICES_RESTART checked); 409 "restart in progress"/"ничего не выбрано" |
| GET | /api/main/app/log?after=<seq> | | `{lines:[{seq,ts,text}], next}` (IPC:LOG_TAIL) |

### 6.2 options
| Метод | Путь | Тело | Ответ / действие |
|---|---|---|---|
| GET | /api/main/options | | `{values:{window_aspect_lock, sp_pin_top, sp_chain_geo_block, proxy_start_port, force_port_takeover, launch_at_startup, start_minimized_tray, reconnect_intervals, auto_rotation_vless_count, auto_rotation_awg_count, telegram_proxy_port}, meta:{start_port:{min:1024,max:55535,default:1080}, tg_port:{min:1024,max:65535,default:9910}, rotation:{min:0,max:200,defaults:{vless:15,awg:5}}, reconnect_default, autostart_supported, layouts:[{key,title,w,h,aspect}]}, parsed:{reconnect_intervals:[int]}}` |
| PATCH | /api/main/options | `{<key>: value, ...}` | валидация как в Tk (раздел 2.2); "хост"-ключи -> IPC:SETTINGS_APPLY; `sp_chain_geo_block:false` без `confirm_geo_off:true` -> 409 с текстом предупреждения; `telegram_proxy_port` -> ответ `{tg_port:{state:"applied"|"applying"|"busy"|"invalid"|"failed", port}}`, итог - SSE `options` |
| POST | /api/main/options/reset | `{key:"reconnect_intervals"|"telegram_proxy_port"}` | дефолт |
| GET | /api/main/options/tg_link | | `{url:"tg://socks?server=127.0.0.1&port=N"}` (копирование - на фронте) |
| GET | /api/main/options/onbridge/plan | | IPC:ONBRIDGE_MIGRATE --dry-run -> `{plan, chain, skip}` |
| POST | /api/main/options/onbridge/migrate | `{confirm:true}` | IPC:ONBRIDGE_MIGRATE -> `{done, skip, errors, backup}` |
| POST | /api/main/options/layout | `{preset}` | изменить размер окна pywebview (не Tk) - решение 9.10 |

### 6.3 backup
| Метод | Путь | Тело | Ответ / действие |
|---|---|---|---|
| GET | /api/main/backup | | `{dir, default_dir, auto_enabled, interval_hours, last_backup_time, has_password, fingerprint}` (пароль не отдаётся, 9.4) |
| PATCH | /api/main/backup | `{dir?, auto_enabled?, interval_hours?}` | interval: число >0 (валидация строже Tk, 9.5) |
| PUT | /api/main/backup/password | `{password}` | пусто -> 422 "Введите пароль перед сохранением"; -> `{fingerprint}` |
| POST | /api/main/backup/fingerprint | `{password}` | `{fingerprint}` (или считать на фронте SubtleCrypto) |
| GET | /api/main/backup/list?dir= | | `{items:[{filename, path, size_kb, modified}]}` (все, фронт режет до 12 или пагинирует) |
| GET | /api/main/backup/dirs?path= | | обзор папок на сервере для выбора (или pywebview dialog, 9.11) |
| POST | /api/main/backup/export | `{password?, dir?}` | live: IPC:BACKUP_EXPORT -> `{ok, path, last_backup_time}` |
| POST | /api/main/backup/restore | `{path, password?}` | live: IPC:BACKUP_RESTORE -> `{ok, count}`; 409 "Не удалось расшифровать..." |
| POST | /api/main/backup/upload | multipart .hbak | кладёт в папку бэкапов и возвращает path (замена askopenfilename) |
| POST | /api/main/backup/wipe | `{confirm:"DELETE"}` | live: IPC:FACTORY_RESET; без слова 422 |

### 6.4 wsl
| Метод | Путь | Тело | Ответ / действие |
|---|---|---|---|
| GET | /api/main/wsl/status?port=1015 | | `{module, installed, distro, kernel_isolation, port:{port, ok, latency_ms}}` (будит WSL - вызывать только по открытию вкладки/кнопке) |
| GET | /api/main/wsl/active_port | | порт первого работающего узла из NODE_LIST или 1015 |
| POST | /api/main/wsl/apply | `{port}` | фоновая задача -> `{job}`; лог в SSE `wsl_log`; итог `wsl_done {action, ok}` |
| POST | /api/main/wsl/audit | `{port}` | `{job}` -> SSE `wsl_log`, итог `{dns_leak_protected, direct_leak_detected, verdict}` |
| POST | /api/main/wsl/remove | `{confirm:true, full_clean?:false}` | `{job}` |
| GET / DELETE | /api/main/wsl/log | | журнал задач WSL веб-вида (свой буфер бэкенда) |

### 6.5 localization
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /api/main/localization | | `{lang, languages:[{code:"en",label:"🇬🇧 English (По умолчанию)"},{code:"ru",label:"🇷🇺 Русский (Исходный)"}]}` |
| PUT | /api/main/localization | `{lang}` | неизвестный -> 422; live: SETTINGS_APPLY {language} (хост перестраивает Tk) |
| GET | /api/main/i18n?lang= | | словарь TRANSLATIONS[lang] (с fallback en) для текстов SPA |

### 6.6 update
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /api/main/update | | `{current, latest:{version,tag,page_url,notes}|null, available, checked_at, checking, downloading, pct, status_text, error, frozen}` (IPC:UPDATE_STATE) |
| POST | /api/main/update/check | | IPC:UPDATE_CHECK -> `{started}`; итог SSE `update` |
| POST | /api/main/update/start | `{confirm:true}` | не frozen -> `{open_url}`; frozen -> IPC:UPDATE_START (хост скачает, свапнет и завершится; веб-окно потеряет хост -> баннер) |

### 6.7 tray
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /api/main/tray | | `{supported, icon:"gray|green|yellow|red", title, items:[{id, text, checked?, enabled, visible, children?}]}` - зеркало меню для превью/управления |
| PATCH | /api/main/tray | `{launch_at_startup?, start_minimized_tray?, wsl_watchdog_enabled?, restart_wsl?, restart_work_proxy?, restart_system_proxy?, restart_telegram_proxy?}` | SETTINGS_APPLY |
| POST | /api/main/tray/action | `{id:"show"|"restart_services"|"restart_telegram"|"exit"|"mod:<id>"}` | соответствующая IPC (exit требует confirm) |

### 6.8 SSE /api/main/events
`app` (шапка: counts, update, services.busy, watchdog) - при подключении и на изменения; `log` `{seq,ts,text}` -
строки журнала хоста (опрос LOG_TAIL раз в 1 с); `options` `{key,value,state?}` - применение TG-порта, внешние
изменения settings.json (бэкенд следит за mtime); `services` `{phase:"start"|"done"|"error", which, summary}`;
`backup` `{event:"exported"|"restored"|"auto", path?, count?}`; `wsl_log` `{job, level, msg}`, `wsl_done`;
`update` (как GET /update); `host` `{up}`.

---

## 7. React-компоненты и data-testid

Каталоги: `src/main/shell/` (оболочка), `src/main/options/`, `src/main/backup/`, `src/main/wsl/`,
`src/main/localization/`, `src/main/update/`, `src/main/tray/`, общие `src/main/shared/`.

| Компонент | Содержимое | data-testid ключевых элементов |
|---|---|---|
| `MainShell` | левая навигация, шапка, область вкладки, баннер "хост не отвечает" | `main-shell`, `nav-<key>` (overview, mods, proxies, options, backup, wsl, localization, update), `host-banner` |
| `HeaderBar` | бейдж WorkSpace, счётчик, кнопки | `hdr-workspace`, `hdr-count`, `hdr-add-socks`, `hdr-conf-batch`, `hdr-restart`, `hdr-restart-menu`, `hdr-refresh`, `hdr-update` (только при обновлении) |
| `RestartServicesMenu` | 4 флага + клик по названию | `rs-flag-wsl|work|system|telegram`, `rs-run-wsl|work|system|telegram`, `rs-hint` |
| `RestartProgress` (вместо HUD) | ход перезапуска, лог | `rs-progress`, `rs-progress-close`, `rs-progress-pin` |
| `LogPanel` (shared) | журнал хоста | `log-panel`, `log-line` |
| `OptionsTab` / `OptionCard` | карточки O1-O10 | `opt-layout-<key>`, `opt-layout-current`, `opt-aspect-lock`, `opt-sp-pin-top`, `opt-onbridge-migrate`, `opt-geo-block`, `opt-start-port`, `opt-start-port-save`, `opt-start-port-status`, `opt-force-port`, `opt-launch-startup`, `opt-start-tray`, `opt-reconnect`, `opt-reconnect-reset`, `opt-rot-vless`, `opt-rot-awg`, `opt-tg-port`, `opt-tg-port-reset`, `opt-tg-port-status`, `opt-tg-link` |
| `OnBridgeMigrateDialog` | план, подтверждение | `onb-plan-row`, `onb-confirm`, `onb-cancel` |
| `ConfirmDialog` (shared) | все askyesno | `confirm-dialog`, `confirm-yes`, `confirm-no` |
| `BackupTab` | B1-B4 | `bk-pwd`, `bk-pwd-eye`, `bk-pwd-save`, `bk-fingerprint`, `bk-dir`, `bk-dir-browse`, `bk-auto`, `bk-interval`, `bk-last`, `bk-export`, `bk-restore-file`, `bk-list`, `bk-list-row`, `bk-list-restore`, `bk-list-refresh`, `bk-wipe` |
| `PasswordPrompt` | ввод пароля при пустом поле | `pwd-prompt`, `pwd-prompt-input`, `pwd-prompt-ok` |
| `FolderPicker` | выбор папки | `folder-picker`, `folder-picker-ok` |
| `WipeDialog` | ввод DELETE | `wipe-input`, `wipe-confirm` |
| `WslTab` | статусы, порт, кнопки, журнал | `wsl-status`, `wsl-kernel`, `wsl-port`, `wsl-port-status`, `wsl-pick-port`, `wsl-dns`, `wsl-leak`, `wsl-apply`, `wsl-audit`, `wsl-remove`, `wsl-refresh`, `wsl-log`, `wsl-log-clear` |
| `LocalizationTab` | радио | `lang-en`, `lang-ru` |
| `UpdateTab` | версии, статус, кнопка | `upd-current`, `upd-latest`, `upd-status`, `upd-check`, `upd-start` |
| `TrayPreview` | зеркало меню трея (раздел/диалог "Трей") | `tray-item-<id>` (show, mods, launch_at_startup, start_minimized_tray, restart_services, restart_telegram, wsl_watchdog, rs_wsl, rs_work, rs_system, rs_telegram, exit) |

---

## 8. Тест-сценарии e2e (sandbox) и опасные места

### 8.1 Сценарии (ui.main.<tab>.spec.ts, только sandbox; mock UI и api-проект)
1. Оболочка: все 8 пунктов навигации, переход и возврат; порядок вкладок перетаскиванием сохраняется (PUT nav_order) и восстанавливается после перезагрузки.
2. Шапка: счётчик `Вкладок: N | Активных: M` совпадает с моком узлов; кнопка обновления видна только при `update.available`.
3. RestartServices: снять все флаги -> запуск -> сообщение "Выберите хотя бы один сервис"; один флаг -> SSE services start/done (мок), кнопка busy -> ✅; клик по названию "Restart WSL" запускает только wsl (в теле `only:"wsl"`).
4. Опции: стартовый порт 1023 и "abc" -> ошибка "Введите число 1024–55535", 2000 -> "✅ Сохранено: 2000", перечитывание GET.
5. Опции: TG-порт 80 -> "Введите порт 1024–65535"; занятый (мок busy) -> "Порт N занят"; 9911 -> applying -> applied (SSE); сброс -> 9910; копирование ссылки = `tg://socks?server=127.0.0.1&port=...`.
6. Опции: интервалы "5, x, 7" сохраняются как текст, `parsed` = [5,7]; сброс -> дефолт.
7. Опции: ротация 250 -> 200 (clamp), "" не пишется.
8. Опции: выключение гео-блока -> диалог предупреждения; Нет -> остаётся включённым; Да -> выключено.
9. Опции: On-Bridge перенос: план из мока, подтверждение -> итог done/skip.
10. Опции: launch_at_startup / start_minimized_tray синхронно меняются в превью трея и наоборот.
11. Бэкап: сохранение пустого пароля -> предупреждение; ввод пароля -> отпечаток совпадает с SHA-256 (вычислить в тесте); экспорт в temp-папку sandbox -> файл появился в списке, last_backup_time обновился; восстановление с неверным паролем -> ошибка; с верным -> count; wipe без DELETE -> кнопка неактивна.
12. Бэкап: интервал "0" / "abc" -> 422; авто-бэкап вкл./выкл. сохраняется.
13. WSL (мок): статус installed/distro/kernel; apply -> поток строк в журнале с уровнями и итоговое сообщение; audit -> метки DNS/утечки; remove требует подтверждения; очистка журнала.
14. Локализация: en -> тексты навигации на английском (из /api/main/i18n), ru обратно; язык сохраняется.
15. Обновление (мок): not checked -> check -> checking -> available 9.9.9; start (не frozen) -> показ ссылки на релиз; ошибка сети -> upd_error.
16. Трей-превью: все пункты, галочки по settings, пункт "Моды" скрыт при пустом списке модов.
17. Хост недоступен (мок 503): баннер, чтение опций из settings работает, "хост"-действия отключены с подсказкой.

### 8.2 Что опасно и как мокать
| Опасное | Где в коде | В sandbox |
|---|---|---|
| Реестр HKCU Run (автозапуск) | autostart.apply (autostart.py:61) | не вызывать; хранить флаг в sandbox-settings, `mock:true`; в pytest - подменить `winreg`/`autostart.apply` |
| WSL: `wsl.exe ... -u root` (будит дистрибутив, пишет /etc/*, nftables, `systemd=true` в wsl.conf), `wsl --shutdown` при RestartServices | firewall_isolate.py:38-311, wsl_restart.py:53, gui.py:770 | полностью мок-модуль (детерминированные статусы и строки журнала); тестам запрещён импорт настоящих wsl-модулей |
| PowerShell Remove-NetFirewallRule | firewall_isolate.py:70 | мок |
| Сеть наружу: GitHub API/скачивание exe, ifconfig.me / api.anthropic.com из WSL | updater.py:109-183, isolation_tester.py | мок updater (фиксированный ReleaseInfo), без сети |
| Свап exe и выход хоста | updater.launch_swap, gui.py:12754 | никогда; в live только по явному подтверждению |
| Завершение хоста / заводской сброс / восстановление (стоп всех прокси) | `_exit`, `_danger_wipe_all`, `_restore_specific_backup` | только sandbox-копии файлов; IPC в тестах не шлётся |
| Живые .env (пароль!), settings.json, instances.json | backup_manager.ENV_FILE/SETTINGS_FILE/INSTANCES_FILE/CONFIG_FILE/IP_HISTORY_FILE/ROOT_DIR (модульные константы, backup_manager.py:35-41) | патчить ВСЕ константы на `PROTO_DATA_DIR`; sandbox .env - свой пустой; `backup_dir` - temp; mod_host.backup_files -> пустой список или sandbox-пути |
| Telegram-диспетчер (порт 9910 и др.) | apply_telegram_port | мок состояний applied/busy/failed; is_port_free - мок |
| IPC 10199 | все live-действия | sandbox не подключается к 10199; host_client с моком |
| Буфер обмена | `_copy_tg_proxy_link` | на фронте `navigator.clipboard` в headless Chrome - проверять по тексту тоста |

---

## 9. Неясности и решения

1. **Статус-бара нет.** `self.status_bar` нигде не создаётся (только `getattr(..., "status_bar")` в 7156, 7804, 7995, 10341, 10373, 11188; тест ставит None). Сообщения `set_status(..., temp_sec)` молча теряются. Решение: в веб-виде сделать тост/строку статуса (SSE `status`?) или не переносить. Нужно решение основного агента.
2. **Значения по умолчанию расходятся:** `start_minimized_tray` - DEFAULT False (settings_manager.py:47), старт окна default True (gui.py:6295), чекбокс Опций True (11758), трей False (13622), восстановление бэкапа False (12191). Если ключа нет в файле, окно уходит в трей, а галочки показывают "выкл". Решение: веб показывает фактическое поведение (True при отсутствии ключа?) или фиксируем ключ в settings при первом сохранении.
3. **Tk не перечитывает settings.json.** Чекбоксы, флаги RestartServices (restart_*_var читаются в `execute_restart_services`, а не файл), язык, TG-порт, aspect lock - только Tk-переменные/память хоста. Запись из веба в файл без команды хосту даст расхождение (например, веб снял флаг WSL, а кнопка Tk/трей всё ещё перезапускает WSL). Решение: новая IPC:SETTINGS_APPLY (req_ipc.md 4.1), применяет через те же обработчики и синхронизирует Tk-переменные.
4. **Пароль бэкапа открытым текстом** в .env и settings.json; Tk предзаполняет поле и показывает по 👁️. Для веба: отдавать только `has_password` + отпечаток, без раскрытия? Или endpoint reveal только в live? Решение пользователя.
5. **Валидации нет** у `reconnect_intervals` и `backup_interval_hours` (сырой текст, второй сохраняется строкой). Веб: строже (интервалы - список целых >0, часы - число >0) или повторять Tk? Предлагаю строже, но читать любые старые значения.
6. **«Взять активный порт прокси»** обращается к `inst.port` (12445), а у ProxyInstance такого атрибута не видно (порт - `get_listen()[1]`); при работающем прокси, вероятно, AttributeError в Tk-callback. Веб: брать порт из NODE_LIST. Проверить/исправить в Tk отдельно (не в этой фазе).
7. **«Снять изоляцию» без full_clean** оставляет /etc/nftables.conf, boot-скрипт и `[boot] command=` в /etc/wsl.conf - после рестарта WSL изоляция вернётся; apply пишет `systemd=true` в wsl.conf. В вебе дать чекбокс "полная очистка (full_clean)"? Решение пользователя.
8. **Журнал WSL = журнал всего приложения** (`_log` дублирует каждую строку в WSL-виджет). В вебе: общий `LogPanel` (IPC:LOG_TAIL) + отдельный журнал задач WSL веб-вида? Предлагаю разделить.
9. **Порядок вкладок:** Tk-ключ `nav_tab_order` содержит Tk-ключи; веб-оболочка может использовать тот же ключ (те же 8 ключей) - тогда перестановка в вебе меняет Tk-порядок (после рестарта хоста). Или свой `webui_main_nav_order`. Решение основного агента (предлагаю общий ключ - те же ключи).
10. **Раскладки окна / размер / Ctrl+1..5** - Tk-специфика. В вебе: адаптивная вёрстка CSS; пресеты - менять размер окна pywebview (`window.resize`) и хранить `webui_window_size`? Или карточку O1 в вебе не показывать.
11. **Файловые диалоги** (askdirectory/askopenfilename) в вебе: pywebview `create_file_dialog` через js_api (только в окне) или серверный обзор папок / загрузка файла. Решение основного агента.
12. **Трей в вебе** - только зеркало/настройки (настоящий трей остаётся у Tk-хоста). tray_widget.py - устаревшее отдельное приложение, не переносится. Подтвердить.
13. **Заводской сброс** в Tk - одно подтверждение (danger_confirm_2 "введите DELETE" есть в i18n, не используется). Веб: двойное (с вводом DELETE) - предлагаю.
14. **Подсказка футера Опций** "действуют после перезапуска" неверна для большинства опций (применяются сразу). В вебе - показывать для каждой опции фактический режим (`applied`).
15. **Тексты WSL-вкладки захардкожены по-русски** (12318, 12327, 12350, 12399, все статусы/журнал). В вебе - ключи i18n (новые) или те же русские строки?
16. **Опасные действия по IPC без авторизации.** Порт 10199 принимает любые локальные подключения; новые FACTORY_RESET / UPDATE_START / APP_EXIT / BACKUP_RESTORE дадут любому локальному процессу остановить/стереть всё. Предлагаю обязательный одноразовый токен подтверждения или ограничить эти команды (решение основного агента, req_ipc.md 4).
17. **Потоки трея:** `_tray_toggle_wsl/_work_proxy/_system_proxy/_telegram_proxy` вызывают `BooleanVar.set()` из потока pystray (13716, 13771...), не через after - потенциальная гонка Tk. Не влияет на веб, отметить для Tk.
18. **`mod_update.py`** к основному окну не относится (только окна модов). Его раздел - группа mods.
19. Авто-ротация: включение (`auto_rotation_enabled`) - в меню Watcher (группа overview); здесь только размеры набора. Согласовать с req_overview.
20. Новые ключи 18-19.11.2026 (`reserve2`, `donor_nodes`, `apps_chain_clone`) во вкладку Опции не выносятся: их ⚙ - в окне
    Цепочек, в ряду модов и в разделе Приложения (так сделано 18-19.11.2026; см. 2.2 и api_settings.md). Так же
    `chains_speed_preset` (19.11.2026): только слайдер в ⚙ окна Цепочек, пресеты и сброс - api_settings.md.
