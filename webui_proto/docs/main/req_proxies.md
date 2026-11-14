# req_proxies - вкладка "Прокси" основного окна (фаза A)

Источник: gui.py (Tk), диалоги и модули из списка группы **proxies** (WORKFLOW.md). Только чтение кода, 14.11.2026.
Ссылки `файл:строка` - по текущему рабочему дереву. Тексты ru - из i18n.py (`TRANSLATIONS["ru"]`), в скобках ключ.
Структура данных - по коду и `instances.example.json` / `settings.example.json` / `config.example.json` (живые файлы не открывались).

Главное для архитектуры (подробно в 5 и 9):
- **instances.json держит Tk в памяти**: `save_all` (gui.py:13128) пишет весь список `get_config()` поверх файла
  (`save_instances` gui.py:763, без слияния). Файл, записанный мимо хоста, перетирается его следующим сохранением
  (то же сказано в onbridge_migrate.py:9-11). Поэтому в live **любая правка узла идёт только через IPC хоста**;
  бэкенд веб-вида instances.json только читает (и то лучше через NODE_LIST).
- settings.json (группы, подписки, служебные цепочки On-Bridge) веб-вид может писать сам, как цепочки
  (`chains_model.save_merged` / `settings_manager`), затем REFRESH хосту.
- Рантайм узла (процесс, health, лог, geo) живёт только в Tk-процессе: статусы и лог - через IPC (опрос).

---

## 1. Карта UI

Вкладка верхнего уровня "🛡️ Прокси" (`nav_proxies`), фрейм `proxies_frame` gui.py:6470, строится лениво
`_build_proxies_tab` gui.py:11486 (при первом открытии, `_tab_builder_for` gui.py:6504).

```
proxies_frame
├─ pagination_bar (gui.py:11491)
│  ├─ [◀ Назад] (pagination_prev)                          prev_page_btn, disabled на 1-й странице
│  ├─ "Страница {page} из {pages} (Аккаунты {start}–{end} из {total})" (pagination_info)
│  └─ [Вперёд ▶] (pagination_next)                         next_page_btn, disabled на последней
└─ sub_notebook (ttk.Notebook, gui.py:11514) - по вкладке на узел, PAGE_SIZE = 10 (gui.py:207)
   └─ вкладка узла: текст " {flag} #{order} {name[:12]}:{port} " (gui.py:11577)
      └─ frame = ProxyInstance.build_tab_ui (gui.py:1354)
         ├─ 1. top (1363)
         │  ├─ ● status_dot (цвет по состоянию)
         │  ├─ status_label: "SOCKS5 — остановлен" (status_stopped) / "SOCKS5 — запускается..." (status_starting) /
         │  │   "Работает: SOCKS5 :{port} | HTTP :{http_port}" (status_running) / "Остановка..." (литерал) /
         │  │   "SOCKS5 — ошибка" (status_error) / "🔒 зарезервирован цепочкой X" (резерв, gui.py:4268)
         │  ├─ [▶  Старт] / [⏹  Стоп] / [⏳ ...] toggle_btn (btn_on / btn_off)
         │  └─ [✕] close_btn (удалить узел)
         ├─ 1.5 name_bar (1390)
         │  ├─ "Имя:" (lbl_proxy_name)  name_label (жирный)  [✎]
         │  └─ "Номер:" (lbl_proxy_order)  order_label "#N"  [🔢]
         ├─ 2. geo_box (1414)
         │  ├─ "Гео-зона / Страна:" (lbl_geo_zone)
         │  ├─ geo_card_label: geo_verified / geo_offline_hint / geo_not_checked / geo_checking (+" (SOCKS5 — остановлен)")
         │  ├─ ip_row: 🌐 GlobeCanvas (globe_check.py) - тултип "Щелчок - проверить доступность узла" (globe_check_tip)
         │  │          ip_history_label "IP {summary}" (ip_line) / "IP ещё не подтверждён" (ip_never_confirmed), щелчок = копировать IP
         │  ├─ [🕘 История соединений] (btn_ip_history)
         │  └─ [🔍 Проверить IP и гео] (btn_check_geo)
         ├─ 3. settings (1458): "Host:" [host_entry] "Port:" [port_entry] [🔓 Освободить порт] (btn_free_port)
         ├─ 3.5 ks_frame (1488): [x] "Killswitch (Защита от утечки IP)" (lbl_killswitch)  бейдж [АКТИВЕН]/[ВЫКЛ]
         │                       [🛡️ Проверить Killswitch] (btn_verify_leak)
         ├─ 3.6 flags_frame (1519): "Флаги / Роли:" (lbl_proxy_flags)
         │  ├─ [x] System_Proxy (sp_chk)   claude_info_lbl (метка узла от модов, скрыта если пусто)
         │  ├─ [x] Work_Proxy   [x] TelegramProxy   [x] 🌉 Bridge
         │  ├─ [x] ⛓ On-Bridge через цепочку (lbl_onbridge_chain), тултип-причина если недоступно
         │  └─ chain_bridge_label "→ <мост> :<port>" / "⛓ On-Bridge · <цепочка>" (кликабельна, скрыта если нет)
         ├─ 3.7 group_frame (1591): "Группа:" (lbl_group) Menubutton "📁 A, B  ▾" / "📂 Unsorted  ▾" + group_menu
         ├─ 4. proto_frame (1615)
         │  ├─ "Протокол:" (lbl_protocol) (o) VLESS (o) SOCKS5 (o) WireGuard (o) AmneziaWG (o) OpenVPN
         │  ├─ vless_container: "VLESS URL:" (lbl_vless_url) [url_entry show="•"] [👁️/🙈] [📋]
         │  ├─ socks_container: карточка "Исходящий SOCKS5:" + сводка + [⚙️ Настроить SOCKS5] [📋]
         │  ├─ wireguard_container: "Исходящий WireGuard:" + сводка + [⚙️ Настроить WireGuard] [📋]
         │  ├─ amneziawg_container: "Исходящий AmneziaWG:" + сводка + [⚙️ Настроить AmneziaWG] [📋]
         │  ├─ openvpn_container: "Профиль OpenVPN" + сводка + [⚙ Настроить OpenVPN]   (без 📋)
         │  └─ [💾  Сохранить и перезапустить] (btn_save_apply)
         └─ 5. "Лог подключения:" (lbl_log) + log_text (ScrolledText, read-only, 7 строк, хвост 500 строк)
```

Связанные кнопки вне вкладки (они создают узлы и переключают на вкладку "Прокси"):
- заголовок окна: [＋  Добавить SOCKS] (btn_new_tab) gui.py:6385 -> `add_new_instance`; [📦 Пакет .conf]
  (btn_conf_batch, тултип cb_tip) gui.py:6391 -> `open_conf_batch_dialog`. Владелец заголовка - settings-misc, действия - здесь.
- Обзор: [🔗 Добавить подписку] (btn_add_subscription) gui.py:6887 -> `open_subscription_dialog`. Владелец - overview.
- `_jump_to_instance` gui.py:11167 / `_show_node` gui.py:8571 (IPC NODE_SHOW, клик по карточке) открывают вкладку узла.

Чего на вкладке НЕТ (вопреки списку в задании; проверено по коду):
- перетаскивания вкладок узлов: `tab_drag.NotebookReorder` повешен только на `nav_notebook` и `mods_notebook`
  (gui.py:6526-6532), порядок узлов задаёт поле `order` (кнопка 🔢);
- контекстного меню на вкладке/ярлыке узла; ПКМ-меню узла есть только на карточке Обзора (`_open_card_context_menu`
  gui.py:10395, группа overview) и ПКМ-меню полей ввода (entry_clipboard.py);
- поля "автостарт" и "резерв" на вкладке: автостарт - Watcher (`watcher_initial_start` gui.py:9063,
  `proxy_watcher.is_enabled` с запасным `autostart_proxies`, proxy_watcher.py:104-111); `autostart_configured_proxies`
  gui.py:12798 - мёртвый код (не вызывается). Резерв ставит только мод Цепочки (IPC NODE_RESERVE), на вкладке он виден
  лишь как отказ старта;
- поддержки vmess / trojan / ss: старт принимает только `vless:// socks5:// socks:// wireguard:// wg:// openvpn:// ovpn://
  amneziawg:// awg://` (gui.py:3092); подписка берёт только vless:// (прочие считаются `unsupported`, subscriptions.py:150);
- кнопок Chrome / ярлыков: Chrome - на карточке Обзора ("◎", gui.py:7300 -> `open_chrome_for` 7447); .bat/.lnk создаются
  сами при создании узла (`_ensure_chrome_instances` gui.py:7480 -> `chrome_launch.ensure_instance` chrome_launch.py:290).
  generate_proxys.py и create_all_socket_launchers.py - отдельные CLI-скрипты без вызова из GUI (жёсткие пути
  `C:\proj\vless2socks\proxys`, `C:\MyFiles\Proxy`, PowerShell-ярлыки, junction'ы) - в веб-вид не переносятся;
- клонирования узла (функций clone/duplicate нет; `copy_url` копирует только ссылку).

---

## 2. Элементы: поведение, данные, валидация

Поля instances.json узла (элемент списка; по коду и instances.example.json): `name, order, url, listen ("host:port"),
username, password, udp, connectTimeout, udpIdleTimeout, logLevel, backend, xrayPath, xrayLegacyConfig, killswitch,
system_proxy/System_Proxy, work_proxy/Work_Proxy, telegram_proxy/TelegramProxy` (пары дублируются всегда),
`sid` ("Proxy-N", service_names.py:24), `groups` [id] (+ старое `group`), `bridge`, `on_bridge` (классика, только снятие),
`bridge_pref`, `bridge_strict`, `chain_bridge {chain, port}`, `chain_reserve {chain, name}`, `on_bridge_migrated`,
`subscription` (id записи подписки), `fallbackProxy` (WG/AWG, по умолчанию сокет System Proxy, gui.py:1126),
`protocol` (старый WG-маппинг), `sendThrough`, `claude_account_num` (1015), бейдж-метки карточки (`_set_badge_label`
gui.py:11412), членство в WorkSpace (workspaces.set_proxy). HTTP-порт = SOCKS + 10000 (`get_http_port` gui.py:1347).
Рантайм-конфиг процесса: `instances/.instance_<global_id>.json` (`_runtime_cfg` gui.py:4497, + `bridgeVia`), удаляется при удалении узла.

| Элемент | Что делает (файл:строка) | Данные | Валидация / условия / побочные эффекты |
|---|---|---|---|
| Пагинация ◀ / ▶ | `_prev_page`/`_next_page` gui.py:11519/11524, `refresh_current_page_tabs` 11539 | `current_page` в памяти | Перестройка вкладок сохраняет открытый узел (`follow`/`keep`); страница не сохраняется в settings |
| Ярлык вкладки | gui.py:11577 | flag (geo_info), order, name[:12], port | Порядок = `sort_instances` (order, global_id) gui.py:6292 |
| status_dot / status_label | `_set_state` gui.py:3845 | рантайм | состояния stopped/starting/running/stopping/error; резерв пишет причину (4268) |
| ▶ Старт / ⏹ Стоп | `toggle_async` gui.py:3031 -> `start_async` 3164 / `stop_async` 3392 | пишет `url`, `listen`, `killswitch`, `fallbackProxy`; request_save | disabled в starting/stopping. Старт: пустой url -> "Введите VLESS URL" (msg_url_required); чужая схема -> msg_url_prefix_any; резерв -> диалог `_tell_reserved` 4278; защищённый узел + новая ссылка -> вопрос `_confirm_pinned_url_change` 1048 (node_ip_change_title/warn); `force_port_takeover` (settings, по умолч. True) - убивает занявших порты SOCKS/HTTP; нет xray -> скачивание (`download_xray` 186); после старта: через 3 с geo-проверка, через 3,5 с проверка killswitch (если включён) |
| Рестарт | на вкладке отдельной кнопки нет; `restart_async` 3502 (из Apply, IPC NODE_RESTART, рестарт-сервисов) | | резерв: стоп и отказ |
| ✕ (закрыть) | `close_instance` gui.py:3574 | удаляет узел из instances.json, `.instance_<id>.json` | последний узел - отказ "Нельзя закрыть последнюю вкладку" (msg_cannot_close_last); askyesno "Подтверждение удаления"/msg_confirm_delete. **Не проверяет** защиту модом и резерв и не знает WorkSpace (в отличие от `delete_proxies_flow` 10703 / `_delete_everywhere` 10773 / IPC NODE_DELETE 13876) - см. 9 |
| Имя + ✎ | `prompt_rename_proxy` gui.py:11400 -> `set_name` 1201 | `name` (strip; пусто -> показ по ремарке/хосту, `get_display_name` 1191) | askstring rename_proxy_title / rename_proxy_prompt (порт); перерисовка вкладок и карточки |
| Номер + 🔢 | `prompt_reorder_proxy` 11428 -> `set_order` 1181 | `order` (int или float >= 0) | "," -> "."; <0 -> err_negative_order; не число -> err_invalid_number; узел может уйти на другую страницу - вкладка следует (follow) |
| geo_card_label | `_format_geo_text` 1876, `check_geo_now` 2885 | geo_info (память), страна-подсказка из ремарки ссылки `_init_geo_from_url` 1335 | |
| 🌐 глобус | `_globe_check_node` gui.py:7189 -> `globe_probe` 4573 (generate_204 через SOCKS узла, ~8 с), `globe_check.run_check` | зелёный = подтверждён в этом запуске (`_ip_confirmed_at`) | одна проверка на порт; остановлен -> сразу fail; красный 2 с (FAIL_MS), затем серый; лог "доступен/нет связи/узел остановлен" |
| IP-строка | `ip_view`/`ip_summary` 2961/2980, клик `copy_proxy_ip` 7144 | ip_history.json (`ip_history.entry`) | "IP 1.2.3.4 · 02.11.26 10:15 · 5 дн. без смены" |
| 🕘 История соединений | `IpHistoryDialog` gui.py:5150 | ip_history.json: история IP + история моста (On-Bridge) за 60 дней (RETENTION_DAYS ip_history.py:42) | только чтение |
| 🔍 Проверить IP и гео | `check_geo_now` 2885 -> `geo_ip.fetch_geo_async` (фон) | geo_info, ip_history.record (`_record_ip_check` 2945) | остановлен -> "(остановлен)", лог "порт не отвечает"; On-Bridge - также IP моста (`check_bridge_ip_now` 4352) |
| Host / Port | host_entry/port_entry 1462/1472 (+ ПКМ-меню буфера) | `listen` - пишется только при Старт/Apply/`get_config` | **валидации нет** (пусто -> 127.0.0.1 / 1081); disabled у защищённого узла (`refresh_route_lock` 1075, значения возвращаются к сохранённым); проверка порта только в "Освободить порт" (int) |
| 🔓 Освободить порт | `free_port` gui.py:3039 -> `kill_processes_on_port` 605 (порт и порт+10000) | | не int -> port_invalid; работающий узел сначала останавливается (blocking); info/warning с текстом результата. **Опасно** (убивает чужие процессы) |
| Killswitch [x] + бейдж | `_on_killswitch_toggled` 1911 -> `_apply_killswitch` 1914 | `killswitch` (по умолч. True для :1015) | save_all; если работает - сразу проверка утечки |
| 🛡️ Проверить Killswitch | `verify_killswitch(manual=True)` 1928 | | остановлен -> info "Запустите прокси перед проверкой утечки."; утечка (реальный IP == выходной, без системного TUN) -> **узел останавливается** и уходит в error; ок -> info killswitch_verified_safe; не более N одновременно (`_LEAK_CHECK_SLOTS`) |
| System_Proxy [x] | `_on_system_proxy_toggled` 1029 | system_proxy + System_Proxy | снять у защищённого узла нельзя (showerror с причиной, галка возвращается); disabled при защите |
| claude_info_lbl | `refresh_route_lock` 1096 <- `_node_tag_label` 8258 (теги модов MOD_NODE_TAGS) | | только показ |
| Work_Proxy [x] | `_on_work_proxy_toggled` 1109 | work_proxy + Work_Proxy | по умолчанию True для :1030 и имени "*worproxy*" |
| TelegramProxy [x] | `_on_telegram_proxy_toggled` 1155 | telegram_proxy + TelegramProxy | + пул диспетчера Telegram, пилюли Watcher |
| 🌉 Bridge [x] | `set_bridge_node` 3984 | `bridge` | включение у On-Bridge работающего -> рестарт; `_on_bridges_changed` 7528 |
| ⛓ On-Bridge через цепочку [x] | `_onbridge_set_many([self], on)` gui.py:7757 | settings.json `chains` (служебная цепочка "On-Bridge · <name>", chains_model.make/remove_onbridge_chain); снимает классический `on_bridge` | disabled если `onbridge_refusal()` (OpenVPN, onbridge_openvpn) и цепочки ещё нет; мост сам себе - пропуск; нет sid -> ошибка "нет служебного имени Proxy-N"; ничего не перезапускает - REFRESH моду Цепочки в фоне (`_onbridge_refresh_mod` 7720), мод недоступен -> лог onbridge_mod_down / chains_mod_missing |
| chain_bridge_label | `refresh_chain_bridge_label` 4129, клик `_open_my_chain` 4120 | `chain_bridge`, служебная цепочка | своя цепочка -> OnBridgeDialog; чужая -> открыть мод Цепочки на ней (`open_chains_mod` 10365) |
| Группа ▾ | `_sync_group_selector` 1241 | `groups` [id] (proxy_groups.py:205-250), список групп settings.json `proxy_groups` | см. 3 (меню) |
| Протокол (5 радио) | `_on_proto_changed` 2068, `_show_proto_container` 2048 | ничего не пишет сам | выбор протокола без ссылки этого типа -> сразу открывает его диалог; начальный протокол - по схеме url (1627-1632) |
| VLESS URL [•••] | url_entry 1684 (show="•") | `url` - сохраняется при Старт/Apply/`get_config` (любое save_all) | **секрет** (uuid). Для не-vless протоколов поле пусто (1690). `get_config` не сохраняет набранную ссылку защищённого узла до подтверждения (3923) |
| 👁️ / 🙈 | `toggle_url_visibility` 2861 | | только показ |
| 📋 (все карточки) | `copy_url` 2874 | | vless - текст поля, иначе `cfg.url`; в буфер **целая ссылка с секретами**; лог "URL Скопировано!" |
| Сводки протоколов | `_format_socks_summary` 1888, `_format_wireguard_summary` 1987, `_format_amneziawg_summary` 2009, `openvpn_dialog.summary` openvpn_dialog.py:40 | | "[remark] host:port (SOCKS5 • user: X)" и т.п.; **при ошибке разбора все четыре возвращают сырой url** (1899, 2003, 2023, openvpn 47) - утечка секрета в UI |
| 💾 Сохранить и перезапустить | `apply` gui.py:3527 | url (vless-поле: WG/AWG-конфиг/ссылка/путь .conf распознаётся и переводит протокол, 3533-3545), listen (если не защищён; :1015 -> killswitch/имя/order по умолчанию), killswitch | save_all, перерисовка; работает -> restart_async, иначе start_async |
| Лог | `_log` 3880, `_flush_log` 3896 | `log_lines` deque(500) в памяти | пакетная запись раз в 200 мс (LOG_FLUSH_MS), автопрокрутка только если внизу; источники: stderr процесса (`_reader` 3594, "готов:"/"ready:" -> healthy), события GUI |

---

## 3. Контекстные меню и диалоги

### 3.1 Меню "Группа ▾" (gui.py:1600-1612, наполнение `_sync_group_selector` 1241)
- по чекбоксу на каждую группу (`proxy_groups.load_groups`) -> `set_group_membership(gid, on)` 1221 (save_all, refresh_overview);
- разделитель (если группы есть);
- "📂 Убрать из всех групп (Unsorted)" (group_menu_clear) -> `clear_groups` 1233;
- "➕ Новая группа…" (group_menu_new) -> `_create_group_from_tab` 1271: `prompt_new_group` gui.py:11000 (askstring,
  предложение `suggest_group_name` 10992; ошибки GroupNameError: err_group_name_taken / err_group_name_empty) ->
  `on_groups_changed` 11033 -> узел добавляется в новую группу. Группа пишется в settings.json `proxy_groups`.
- Заголовок кнопки: "📁 A, B  ▾" или "📂 Unsorted  ▾".

### 3.2 ПКМ-меню полей ввода (entry_clipboard.py:23)
Вставить / Копировать / Вырезать / разделитель / Выделить всё / Очистить (ctx_paste, ctx_copy, ctx_cut, ctx_select_all,
ctx_clear); Ctrl+V/C/X/A в EN и RU раскладке. В вебе - нативное меню браузера, отдельный компонент не нужен.

### 3.3 ПКМ-меню карточки узла (Обзор, gui.py:10395) - для справки, владелец overview
Заголовок-имя; 🛡️ Killswitch [x]; ⛓ On-Bridge через цепочку [x] (disabled у моста / OpenVPN); 🌐 Check IP;
📦 Приложения ▸; при On-Bridge: 🌐🌉 Check IP + Bridge, 🌉 Настройка bridge…; у классического On-Bridge:
"Перенести On-Bridge на цепочки ({n})…"; 🗂 WorkSpace ▸; "Системные категории" (System/Telegram/Work/Bridge [x]);
пункты модов (`_add_node_tag_menu` 8263); "Мои группы" [x] + ➕ Новая группа…; "🗑 Удалить прокси…" -> `delete_proxies_flow`.
Все эти действия есть и на вкладке (кроме Приложений/WorkSpace/пунктов модов) - эндпоинты из раздела 6 общие.

### 3.4 Диалоги

| Диалог | Где | Поля / кнопки | Валидация, подтверждения, итог |
|---|---|---|---|
| SOCKS5: как добавить | `open_socks_dialog` gui.py:2107, модальный | "1. Вставить ссылку": подсказка socks_opt_link_hint, поле ссылки (серый пример SOCKS_LINK_PLACEHOLDER, ссылка socks из буфера подставляется сама), [Применить ссылку]; "2. Заполнить поля" [Открыть настройки…]; [Отмена] | `parse_socks_link`; ошибка - красным msg_socks_link_bad; Enter = применить, Esc = закрыть; итог `_apply_socks_server` 2085 (url, протокол socks5, save_all) |
| SOCKS5 Edit (поля) | `open_socks_manual_dialog` 2229, 420x460 | Common: Name, Address, Port, [Advanced Settings] (только info); Socks: Version (readonly "5"), Username, Password | Address обязателен (msg_addr_required), Port 1-65535 (msg_port_required); **пароль открытым текстом**; Enter/Esc |
| Параметры WireGuard / AmneziaWG | `open_wireguard_dialog` 2401 (AWG: `open_amneziawg_dialog` 2397), 520x680/780 | Интерфейс: Private Key, Address (по умолч. 10.0.0.2/32), DNS, MTU (1420); Пир: PublicKey, Endpoint host, Endpoint port (51820), PSK, AllowedIPs, Keepalive; AWG: текст обфускации (Jc, S1.., H1.., I1..); Name; [📁 Импорт .conf файла] [📋 Вставить raw .conf / ссылку] [📄 Копировать как .conf]; OK / Отмена | обязательны PrivateKey (msg_private_key_required), PublicKey (msg_public_key_required), адрес, порт 1-65535; нечисловые MTU/keepalive -> умолчания; AWG-конфиг в WG-диалоге -> info msg_awg_detected и переоткрытие как AWG; ошибки разбора -> msg_invalid_conf; **ключи и PSK открытым текстом**, "Копировать как .conf" кладёт секреты в буфер; итог: url = srv.to_url(), save_all |
| Профиль OpenVPN | openvpn_dialog.py:53, 600 x до 720 | Профиль .ovpn (текст + [📂 Загрузить .ovpn] [📋 Вставить из буфера], строка разбора remote/inline/логин); Сертификаты: CA, cert, key, PKCS#12, tls-auth, tls-crypt, tls-crypt-v2 (путь + "…" выбор файла, метка "внутри"), key-direction (""/0/1); Авторизация: Логин, Пароль (•), Пароль ключа (•); Подключение: Название, "Подключаться через SOCKS5" (host:port); статус OpenVPN + [Установить OpenVPN] (winget, фон); [Сохранить] [Отмена] | пустой профиль -> ovpn_profile_empty; auth-user-pass без логина -> ovpn_needs_login_err; `build_profile` складывает всё в `instances/openvpn/<global_id>/client.ovpn` (+ auth.txt, askpass.txt - **секреты в файлах**); итог `_apply_openvpn_server` 2033 (url openvpn://..., name = remark) |
| История соединений - {name} | `IpHistoryDialog` 5150 | заголовок ip_line, подсказка ip_history_hint; таблица С / По / Проверок / Итог (✓ ✗ 🌉✓ 🌉✗ 🌉) / IP / Страна-ошибка; [Закрыть] | только чтение; события моста on/off/choice/auto |
| Настройка bridge (классика) | `BridgeSetupDialog` 5026, через `open_bridge_setup` 7582 (узел без служебной цепочки) | шапка bridge_setup_head, "сейчас…"; радио Авто + мосты (● состояние, имя :port · IP); [x] "Только этот мост"; [🌐🌉 Check IP + Bridge] (если работает); Сохранить / Отмена | strict недоступен при Авто; итог `set_bridge_choice` 4307 (bridge_pref, bridge_strict; работающий On-Bridge - рестарт). С вкладки не открывается (только меню карточки / IPC NODE_BRIDGE_SETUP) |
| On-Bridge через цепочку - {name} | onbridge_dialog.py:58 `OnBridgeDialog`, через `_onbridge_open_dialog` gui.py:7917 (клик по chain_bridge_label) | шапка onbridge_head, "Мост сейчас"; источник "Мосты из:" (🌉 группы Bridge / ⭐ наборов избранного) + наборы [x]; таблица мостов: [x] "В пуле" + радио "Первым" (Авто = живой с наименьшим пингом); [Расширенно…] (мод Цепочки FOCUS) [Удалить текущий мост] [Сохранить] [Отмена] | пул пуст -> onbridge_all_off, Сохранить disabled; снятый мост не может быть "Первым"; смена источника/набора применяется сразу (`_onbridge_source` 7840) и окно открывается заново; удалить мост нельзя для последнего в пуле; Сохранить -> `_onbridge_set_pool` 7822 (chains_model.set_onbridge_pool: pref, pool_exclude) |
| Перенос On-Bridge на цепочки | onbridge_dialog.py:309 `MigrateDialog` <- `_onbridge_migrate_flow` 7943 (только из меню карточки) | список плана (`onbridge_migrate.plan`), [Перенести (n)] / Отмена | бэкап instances.json+settings.json в backups/onbridge_<ts>/ (`onbridge_migrate.backup`), затем migrate + save_all + chains |
| Пакетное добавление .conf | conf_batch_dialog.py:117 `ConfBatchDialog` (не модальный, один экземпляр, `open_conf_batch_dialog` gui.py:12872) | зона перетаскивания (файлы, папки, .zip; клик или [Выбрать файлы…]); Ctrl+V - файлы из Проводника или текст; список: [x], бейдж WG/AV/AWG/!, имя (редактируемое), тип, endpoint, статус (готово / дубликат: X / ошибка: …), ✕; "Будет добавлено: N"; [Добавить] | разбор conf_batch.py (`read_paths` 272, `read_text` 316; лимиты 1 МБ, 500 записей zip); дубликат = endpoint + приватный ключ (`mark_duplicates` 389), галки по умолчанию сняты; Добавить disabled при 0; пустое имя -> из файла; ошибка (нет портов) - строка статуса, ничего не создано. Окно **никогда не показывает ключ и ссылку** (conf_batch_dialog.py:8). Итог `add_conf_batch` gui.py:12886 |
| Добавить подписку (мастер) | `SubscriptionDialog` gui.py:5585 (один экземпляр) | Шаг 1: тип (только "Подписка с VLESS-прокси"); Шаг 2: URL (Enter = далее); Шаг 3: группа (o существующая [combo] / o новая [имя]), [x] "Сразу запустить добавленные прокси", подсказка портов; результат: добавлено N, порты, группа; пропущено dup/other/bad; маршрут загрузки | URL http(s) (err_sub_bad_url); имя новой группы (GroupNameError); загрузка в потоке: напрямую, затем через HTTP-порты работающих узлов (System Proxy первым), UA v2rayN, лимит 5 МБ; ошибки err_sub_network / err_sub_http / err_sub_format / err_sub_no_ports / err_sub_no_links; во время загрузки закрыть нельзя. Итог `add_subscription_proxies` 12949 |
| Переименование / номер | `simpledialog.askstring` 11403 / 11430 | одно поле | см. 2 |
| Удаление (✕ вкладки) | askyesno 3578 | Да/Нет | см. 2 и 9 |
| Защищённый узел (новая ссылка) | askyesno 1059 (WARNING) | Да/Нет | Нет -> старая ссылка возвращается в поле |
| Резерв цепочки | showinfo 4284 | | "{name}: зарезервирован цепочкой X. Пока цепочка держит этот выход, прокси нельзя запустить." |
| Killswitch / Освободить порт | showinfo/showwarning 1932-1970, 3055 | | см. 2 |

Создание узлов:
- `add_new_instance` gui.py:12823: шаблон config.json (`load_base_config` 648), url "", первый свободный порт от
  `proxy_start_port` (settings, 1080, `subscriptions.allocate_ports` - порт и порт+10000 свободны), order = max+1,
  name "Proxy N" (порт 1015 -> System Proxy, killswitch, order 0), присоединение к показанному WorkSpace
  (`_join_shown_workspace` 12813), sid при save_all, Chrome-экземпляр (.bat/.lnk) в фоне; переход на вкладку нового узла.
- `add_conf_batch` 12886: порты выделяются заранее (нехватка - ничего не создано), имена уникализируются
  (`unique_names` conf_batch.py:410, "имя (2)"), `subscriptions.build_proxy_config` (флаги сброшены, killswitch False), ремарка в url.
- `add_subscription_proxies` 12949: то же для vless-ссылок + группа (создаётся при нужде) + запись подписки
  settings.json `subscriptions` [{id "sub_xxx", url, type, group, last_added, updated}] (subscriptions.py:255), поле узла
  `subscription`; start_after -> start_async каждому. Повторного обновления подписки (refresh) в коде нет.

Горячие клавиши: на самой вкладке своих нет. В диалогах: Enter = OK/Применить/Сохранить, Esc = закрыть (все диалоги);
Ctrl+V в пакетном окне (по keycode 86, работает в RU раскладке, conf_batch_dialog.py:29,311); Ctrl+V/C/X/A в полях.
Глобальные Ctrl+1..N - пресеты окна (gui.py:9552, settings-misc).

---

## 4. Фоновое поведение

| Что | Где | Период / триггер | Эффект на вкладке |
|---|---|---|---|
| Health-sweep всех узлов | `_start_status_sweep` gui.py:14169 (пул 16 потоков), `check_health_sync` 3646, `apply_health_status` 3697 | `status_poll_interval_s` (5 с, 2..600) | смена state (running/starting/error/stopped), self-recovery (3 неудачи, кулдаун 45 с, не более 3 подряд), подхват чужого процесса на порту ("Preexisting process"), сирота на порту остановленного - освобождение порта |
| Туннельная проба | там же | каждые 20 с (On-Bridge 10 с); глубокая для System/On-Bridge/Bridge/цепочка/WG/AWG (`_deep_probe` 4486); Telegram - MTProto | `_upstream_failures` -> error |
| server_health | `server_health.check_pool` (после sweep), store runtime/server_health.json | rate-limited | рейтинг для Auto-Rotation; на вкладке не виден |
| Автопереподключение | `_watcher` 3616 (выход процесса) -> `_schedule_reconnect` 1296 | интервалы `reconnect_intervals` ("10, 15, 30, 60, 120, 180, 30") | лог "Auto-reconnect #N scheduled in Xs", решает Watcher (`watcher_allows` 9057) |
| Watcher / Reviver | `_watcher_tick` 9105 после каждого sweep | | поднимает упавшие наблюдаемые узлы |
| Auto-Rotation | `_auto_rotation_tick` 9255 (auto_rotation.py) | 30 с (первый 20 с) | стартует/стопит узлы набора (N VLESS + M AWG) |
| Старт программы | `watcher_initial_start` 9063 (через 500 мс) | один раз | очереди старта по 12 (START_CONCURRENCY), шаг 150 мс |
| Geo после старта | `_on_start_success` 3272 | +3 с | geo_card, IP-строка, глобус |
| Killswitch после старта | 3275 | +3,5 с | возможна остановка при утечке |
| keep_fresh узлы модов | `_tagged_upkeep` 14261 | FRESH_UPKEEP_PERIOD_S | свежая geo-проверка, ротация мостов On-Bridge (рестарт) |
| Мосты | `_on_bridge_up` 7594 / `_on_bridge_down` 7620 / `_repick_bridge` 4442 | события health | рестарт On-Bridge узлов через другой мост |
| IPC от модов | NODE_CHAIN_BRIDGE / NODE_RESERVE / NODE_DELETE / NODE_SET_ON_BRIDGE / MOD_NODE_TAGS | по запросу | меняются chain_bridge_label, статус резерва, route lock, список вкладок |
| Лог | `_reader` (stderr) + `_flush_log` | 200 мс пачкой | хвост 500 строк |
| Сохранение | `request_save` 13110 (1 с, одно на пачку) / `save_all` | после старта и правок | instances.json перезаписывается целиком |

---

## 5. Источники данных и действия; IPC хоста

### 5.1 Существующие команды IPC 127.0.0.1:10199 (vless2socks/ipc_server.py:60-67, gui.py:13844, 8780)
Формат: одна строка запроса, одна строка JSON-ответа (`{"ok":..., ...}`); простые команды отвечают `OK`/`PONG`/`UNKNOWN`.

| Команда | Ответ | Применимо в веб-виде |
|---|---|---|
| `NODE_LIST` (gui.py:8785, `_node_dict` 8745) | `{ok, nodes:[{sid, port, listen, name, order, running, healthy, transitioning, system_proxy, work_proxy, telegram_proxy, bridge, bridge_node, on_bridge, ip, country, flag, proto, server_key, key_hash, groups, workspaces, ip_shown, ip_at, ip_confirmed, bridge?{via, ip, at, port, name, confirmed, direct, summary}, chain_bridge, onbridge_chain, reserved}]}` | список вкладок и статусы (опрос). **Нет**: killswitch, url-сводки без секретов, state (stopping/error/starting различимы плохо), лог, бейджи, route-lock причина, subscription, http-порт (выводится), global_id |
| `NODE_START/NODE_STOP/NODE_RESTART <port>` (8823-8836) | `{ok, running}` / `{ok:false, error}` (резерв: причина) | Старт/Стоп/Рестарт. Отличие от кнопки: нет вопроса о защищённой ссылке и окна резерва (ошибка текстом) |
| `NODE_CHECK_IP <port> [bridge]` (8808) | `{ok}` / `node stopped` / `node is not On-Bridge` | 🔍 Проверить IP и гео (результат не возвращается - читать NODE_LIST позже) |
| `NODE_SHOW <port>` | `{ok}` | показать вкладку в Tk (кнопка "открыть в старом виде") |
| `NODE_BRIDGE_SETUP <port>` | `{ok}` | открывает Tk-диалог моста - в вебе не годится, только как запасной путь |
| `NODE_CONF <sid>` (8839) | `{ok, sid, name, proto, url}` - **ссылка с секретами** | только для "показать/копировать ссылку" по явному действию; не логировать |
| `NODE_DELETE <sid>...` (13876) | `{ok, deleted:[sid], refused:[{sid, reason}]}` / `{ok:false, error:"cannot delete the last proxy"}` | удаление (подтверждение - в вебе). Отказывает защищённым и резерву (строже, чем ✕ вкладки) |
| `NODE_SET_ON_BRIDGE <sid> <0/1>` (13943) | `{ok, sid, port, on_bridge, chain, running, restarting:false}` | ⛓ On-Bridge через цепочку |
| `NODE_CHAIN_BRIDGE`, `NODE_RESERVE` | | только моды Цепочки; веб-виду не нужны |
| `ONBRIDGE_MIGRATE [--dry-run]` (8002) | `{ok, dry_run, plan, backup, done, skip, errors}` | диалог переноса (dry-run = план) |
| `SERVICES_RESTART <wsl/work/system/telegram>`, `RESTART`, `REFRESH`, `SHOW`, `PING` | | REFRESH после записи settings.json; PING для meta.host_up |
| неизвестная команда -> `_ipc_on_other` 8868 (релей модам) | ответ мода или `UNKNOWN` | признак "команда не поддерживается старым хостом" |

### 5.2 Функции моделей (для бэкенда; часть - чистые, можно вызывать в бэкенде)
- Чистые (без Tk): `conf_batch.read_paths/read_text/mark_duplicates/unique_names` (conf_batch.py:272/316/389/410);
  `subscriptions.validate_subscription_url/fetch_subscription/decode_subscription/extract_vless_links/allocate_ports/
  build_proxy_config/record_subscription/load_subscriptions/get_start_port` (subscriptions.py:75-273);
  `proxy_groups.load_groups/create_group/validate_new_name/group_ids_of` (proxy_groups.py:133-250);
  `ip_history.history/bridge_history/entry/stable_days` (ip_history.py, файл ip_history.json);
  `chains_model.onbridge_chain/set_onbridge_pool/set_onbridge_source/drop_current_bridge/sets_by_type/onbridge_sources/
  sets_problem/hop_sets/bridge_source` (как вызывает gui.py:7822-7915); `onbridge_migrate.plan` (onbridge_migrate.py:182);
  `vless2socks.url.parse_socks_url/parse_socks_link/parse_wireguard_url/parse_amneziawg_url/parse_wireguard_conf/
  parse_proxy_url/parse_awg_text/SocksServer/WireGuardServer/AmneziaWGServer/OpenVPNServer` (сборка url);
  `vless2socks.openvpn.parse_ovpn/build_profile/find_openvpn`; `openvpn_dialog.summary`; `chrome_launch.launch/
  ensure_instance/toast_failure` (chrome_launch.py:172/290/389); `apps_model.proto_of_url`; `geo_ip.extract_country_hint`.
- Только в Tk-процессе (нужен IPC): всё про ProxyInstance (`start_async/stop_async/restart_async/apply/free_port/
  verify_killswitch/check_geo_now/set_*`, `log_lines`, geo_info, `_set_state`), `save_all`, `add_new_instance`,
  `add_conf_batch`, `add_subscription_proxies`, `_remove_instances`, `set_bridge_choice`, `_globe_check_node`.

### 5.3 Действие -> IPC (есть / нужна новая)

| Действие (Tk) | IPC сейчас | Нужно |
|---|---|---|
| Список вкладок, пагинация | NODE_LIST | расширить NODE_LIST полями ниже **или** новая `NODE_DETAIL <sid>` |
| Детали вкладки (killswitch, state, сводка upstream без секретов, has_url, proto, route_lock причина, node_tag_label, reserve_reason, chain_bridge_text, bridge_choice, subscription, http_port, upstream_reason) | нет | **NODE_DETAIL <sid>** -> `{ok, node:{...}}` |
| Лог узла | нет | **NODE_LOG <sid> [<after_seq>]** -> `{ok, seq, lines:[...]}` (хвост log_lines, нумерация строк) |
| Старт / Стоп / Рестарт / toggle | NODE_START/STOP/RESTART (по порту) | есть; желательно принимать sid |
| Сохранить и перезапустить | нет (Apply читает виджеты) | **NODE_APPLY <sid> [confirm_pinned]** + до него NODE_SET (url/listen/killswitch) |
| Имя, номер, host:port, killswitch, флаги System/Work/Telegram/Bridge, группы | нет | **NODE_SET <sid> <json>** - поля `name, order, listen, killswitch, system_proxy, work_proxy, telegram_proxy, bridge, groups` через сеттеры ProxyInstance (с теми же отказами: route lock, отрицательный order) -> `{ok, node}` / `{ok:false, error, field}` |
| Смена ссылки (VLESS-поле, SOCKS, WG, AWG, OpenVPN) | нет | **NODE_SET_URL <sid> <json {url, name?}>** (url собирает бэкенд из полей, `to_url()`), с проверкой схемы, `_confirm_pinned_url_change` -> `{ok:false, error:"pinned", reason}` без флага `confirm`; ответ без url. Для OpenVPN - **NODE_SET_OPENVPN <sid> <json>** (профиль, вложения, логин/пароли; build_profile в каталог узла на стороне хоста, т.к. путь зависит от global_id) |
| Освободить порт | нет | **NODE_FREE_PORT <sid>** -> `{ok, message}` |
| Проверить Killswitch | нет | **NODE_VERIFY_KS <sid>** -> `{ok, started}`, результат в NODE_DETAIL/лог (`ks_check:{state, real_ip, exit_ip, msg}`) |
| 🌐 глобус (generate_204) | нет (NODE_CHECK_IP - это geo, другое) | **NODE_GLOBE <sid>** -> `{ok, started}` / `{ok:false, error:"busy"}`; состояние globe в NODE_DETAIL |
| 🔍 Проверить IP и гео | NODE_CHECK_IP | есть |
| IP-история | нет | бэкенд читает ip_history.json сам (только чтение, без IPC) |
| Копировать IP | нет | клиент (ip_shown из NODE_LIST) |
| Показать/копировать ссылку | NODE_CONF | есть (секрет; только по явному действию) |
| Добавить узел | нет | **NODE_ADD [<json {url?, name?}>]** -> `{ok, node}` (= add_new_instance без переключения вкладки Tk) |
| Пакет .conf | нет | **NODE_ADD_BATCH <json [{url, name}]>** -> `{ok, created:[{sid, port, name}]}` / `{ok:false, error:"no_ports"}` (= add_conf_batch) |
| Подписка | нет | **NODE_ADD_SUB <json {url, links:[...], group_id?, new_group?, start_after}>** -> `{ok, ports, group_id, group_name, subscription, created:[sid]}` (загрузку и разбор делает бэкенд, хост только создаёт узлы) |
| Удалить (✕) | NODE_DELETE | есть (строже Tk-кнопки; WorkSpace-вариант - через workspaces, см. 9) |
| On-Bridge через цепочку | NODE_SET_ON_BRIDGE | есть |
| On-Bridge: пул / источник / удалить мост | нет | бэкенд сам: chains_model + `save_merged` + REFRESH моду Цепочки и хосту (как веб-вид цепочек); новые IPC не нужны |
| Классический выбор моста | NODE_BRIDGE_SETUP (Tk-окно) | **NODE_BRIDGE_CHOICE <sid> <port/auto> [strict]** (= set_bridge_choice) - низкий приоритет (классика уходит) |
| Перенос On-Bridge | ONBRIDGE_MIGRATE | есть |
| Новая группа | нет | бэкенд сам (proxy_groups в settings.json) + REFRESH; членство - через NODE_SET groups |
| Chrome узла | нет | бэкенд сам (`chrome_launch.launch` в потоке; читает instances.json только на чтение) |
| События (статусы, лог) | нет push | опрос NODE_LIST/NODE_DETAIL/NODE_LOG ~1 с; опционально **NODE_EVENTS** (long-poll) позже |

Старый хост без новых команд: `_ipc_on_other` вернёт `UNKNOWN` -> бэкенд отдаёт 501 `{detail:"хост не поддерживает <CMD>, обновите vless2socks"}`, UI блокирует действие.

---

## 6. Предлагаемые эндпоинты /api/main/proxies и SSE

Ошибки как у цепочек: `{detail}`; 404 нет узла, 409 отказ модели/хоста (русская причина), 422 плохой ввод, 501 хост не знает
команду, 503 хост не отвечает. **Ни один ответ не содержит url, ключей, паролей, uuid** - кроме явных `/secret` и `/export_conf`.
Узел адресуется `sid` ("Proxy-N").

### Node (общая модель ответа)
`{sid, port, http_port, listen, host, name, order, tab_label, flag, country, proto ("vless"|"socks5"|"wireguard"|"amneziawg"|"openvpn"|""),
has_url, upstream_summary (без секретов, без отката на сырой url), state ("stopped"|"starting"|"running"|"stopping"|"error"|"reserved"),
running, healthy, transitioning, status_text, killswitch, system_proxy, work_proxy, telegram_proxy, bridge,
onbridge_chain {id, name, bridge_text}|null, onbridge_refusal, chain_bridge {chain, name, port}|null, reserved {chain, name}|null,
route_lock (причина или ""), tag_label {text, color}, groups:[id], workspaces:[id], subscription,
ip {shown, at, stable_days, confirmed, summary}, globe ("idle"|"checking"|"ok"|"fail"), bridge_view|null, ks_check|null, mock?}`

| Метод | Путь | Тело | Ответ / IPC |
|---|---|---|---|
| GET | /api/main/proxies | `?page=&size=10` | `{items:[Node], page, pages, total, start, end}` (NODE_LIST + NODE_DETAIL) |
| GET | /api/main/proxies/{sid} | | Node (NODE_DETAIL) |
| POST | /api/main/proxies | `{name?}` | Node нового узла (NODE_ADD) |
| PATCH | /api/main/proxies/{sid} | `{name?, order?, host?, port?, killswitch?, system_proxy?, work_proxy?, telegram_proxy?, bridge?, groups?}` | Node (NODE_SET); 409 route lock / 422 order<0, порт не 1..65535 |
| PUT | /api/main/proxies/{sid}/upstream | `{proto:"vless", url}` \| `{proto:"socks5", link}` \| `{proto:"socks5", fields:{name,address,port,username,password}}` \| `{proto:"wireguard"\|"amneziawg", fields:{private_key,local_address,dns,mtu,public_key,endpoint,port,psk,allowed_ips,keepalive,awg_text?,name}}` ; `confirm_pinned?` | Node (NODE_SET_URL); 409 `{detail, code:"pinned"}` -> UI спрашивает и повторяет с confirm_pinned |
| PUT | /api/main/proxies/{sid}/openvpn | `{ovpn_text, attachments:{tag: file}, key_direction, username, password, key_password, name, via}` (multipart) | Node (NODE_SET_OPENVPN) |
| POST | /api/main/proxies/parse_conf | `{text}` или файл; `kind` | `{kind:"wireguard"\|"amneziawg", fields:{...}, switched_to_awg}` - для заполнения формы (секреты уходят в форму только этого пользователя; см. 9) |
| POST | /api/main/proxies/{sid}/export_conf | `{fields}` | `{text}` (.conf с ключами) - явное действие |
| GET | /api/main/proxies/{sid}/upstream_form | | поля формы текущего upstream с замаскированными секретами (`private_key:"••••", has_private_key:true`); `?reveal=1` - явное раскрытие |
| GET | /api/main/proxies/{sid}/secret | | `{url}` (NODE_CONF) - "👁 показать" / "📋 копировать"; не кэшировать, не логировать |
| POST | /api/main/proxies/{sid}/apply | `{confirm_pinned?}` | Node (NODE_APPLY) |
| POST | /api/main/proxies/{sid}/start, /stop, /restart, /toggle | | Node (NODE_START/STOP/RESTART); 409 резерв с причиной |
| POST | /api/main/proxies/{sid}/free_port | | `{ok, message}` (NODE_FREE_PORT); UI спрашивает подтверждение |
| POST | /api/main/proxies/{sid}/check_geo | `{with_bridge?}` | `{ok, started}` (NODE_CHECK_IP), результат - SSE `proxies.check` |
| POST | /api/main/proxies/{sid}/globe | | `{ok, started}` (NODE_GLOBE) |
| POST | /api/main/proxies/{sid}/verify_killswitch | | `{ok, started}` (NODE_VERIFY_KS) |
| GET | /api/main/proxies/{sid}/ip_history | | `{head, rows:[{kind:"ip"\|"bridge"\|"event", from, to, n, result, ip, info}]}` (ip_history.json) |
| GET | /api/main/proxies/{sid}/log | `?after=<seq>` | `{seq, lines}` (NODE_LOG) |
| DELETE | /api/main/proxies/{sid} | `?mode=delete\|ws` | `{ok, deleted, refused}` (NODE_DELETE; mode=ws - вынуть из WorkSpace, см. 9) |
| POST | /api/main/proxies/{sid}/onbridge | `{on}` | Node (NODE_SET_ON_BRIDGE) |
| GET | /api/main/proxies/{sid}/onbridge | | `{chain:{id,name}, source, sets:[{id,name,n,checked,why}], bridges:[{sid,name,port,state,ip,in_pool,pref,now}], pref, excluded, can_drop, drop_problem}` |
| PUT | /api/main/proxies/{sid}/onbridge/pool | `{pref, exclude:[sid]}` | то же (chains_model.set_onbridge_pool + save_merged + REFRESH) |
| POST | /api/main/proxies/{sid}/onbridge/source | `{source:"group"\|"sets", set_ids}` | то же / 409 причина |
| POST | /api/main/proxies/{sid}/onbridge/drop | | то же + `{dropped:{old,new}}` / 409 |
| GET / PUT | /api/main/proxies/{sid}/bridge_choice | `{pref:null\|port, strict}` | классика (NODE_BRIDGE_CHOICE), только для узлов без служебной цепочки |
| GET / POST | /api/main/proxies/onbridge_migrate | | GET = план (ONBRIDGE_MIGRATE --dry-run), POST = перенос |
| POST | /api/main/proxies/{sid}/chrome | | `{ok, started}`, SSE `proxies.chrome {sid, ok, error?}` |
| POST | /api/main/proxies/conf_batch/read | multipart files / `{text}` | `{items:[{token, name, kind, provider, type_title, badge, endpoint, error, duplicate, status}]}` - url держится на сервере по token, наружу не уходит |
| POST | /api/main/proxies/conf_batch | `{items:[{token, name}]}` | `{created:[Node], ports}` (NODE_ADD_BATCH); 409 no_ports |
| POST | /api/main/subscriptions/preview | `{url}` | `{route, count, duplicates, unsupported, invalid, token}` (fetch в бэкенде; ссылки по token) |
| POST | /api/main/subscriptions | `{token, group_id? \| new_group?, start_after}` | `{ports, group_id, group_name, subscription, created:[sid]}` (NODE_ADD_SUB) |
| GET | /api/main/subscriptions | | `[{id, url_host (без пути/токена), type, group, last_added, updated}]` |
| GET / POST | /api/main/groups | `{name}` | список / создать (общий с overview) |
| GET | /api/main/openvpn/status | | `{installed, exe}`; POST /api/main/openvpn/install - только live, по подтверждению (winget) |
| GET | /api/main/proxies/meta | | `{start_port, page_size:10, host_up, host_caps:[команды], schemes}` |

SSE (общий поток оболочки, например `/api/main/events`):
- `proxies.status` `{sid, state, running, healthy, transitioning, status_text, flag, country, ip, globe, onbridge_chain, chain_bridge, reserved}` - только изменения (опрос NODE_LIST ~1 с);
- `proxies.log` `{sid, seq, lines}` - для открытой вкладки (подписка `?log=<sid>`), опрос NODE_LOG ~0,5-1 с;
- `proxies.changed` `{reason:"added"|"deleted"|"renamed"|"order"|"settings"}` - состав/порядок изменился вне веб-вида: перечитать список;
- `proxies.check` `{sid, kind:"geo"|"globe"|"killswitch"|"bridge_ip", state:"running"|"ok"|"fail", detail?}`;
- `proxies.chrome` `{sid, ok, error?}`;
- `proxies.import` `{token, state:"loading"|"done"|"error", detail?}` - загрузка подписки;
- sandbox: те же события с `mock:true`.

---

## 7. React-компоненты и data-testid

`src/main/proxies/`:
- `ProxiesPage` - пагинация + полоса вкладок + `NodeTab`. testid: `proxies-page`, `proxies-prev`, `proxies-next`,
  `proxies-page-info`, `proxies-tab-{sid}`, `proxies-tabpanel-{sid}`.
- `NodeHeader` - статус, Старт/Стоп, ✕: `node-status-dot`, `node-status-text`, `node-toggle`, `node-delete`.
- `NodeNameBar`: `node-name`, `node-rename`, `node-order`, `node-reorder` (инлайн-редактор вместо askstring).
- `NodeGeoCard`: `node-geo-text`, `node-globe`, `node-ip-line` (клик = копировать), `node-ip-history`, `node-check-geo`.
- `NodeListen`: `node-host`, `node-port`, `node-free-port`.
- `NodeKillswitch`: `node-killswitch`, `node-ks-badge`, `node-verify-ks`.
- `NodeFlags`: `node-flag-system`, `node-flag-work`, `node-flag-telegram`, `node-flag-bridge`, `node-onbridge`,
  `node-tag-label`, `node-chain-bridge`.
- `NodeGroupMenu`: `node-groups`, `node-group-item-{id}`, `node-group-clear`, `node-group-new`.
- `UpstreamEditor` (радио + карточка протокола): `node-proto-{vless|socks5|wireguard|amneziawg|openvpn}`, `node-url`
  (маска, `SecretField`), `node-url-reveal`, `node-url-copy`, `node-upstream-summary`, `node-upstream-edit`, `node-apply`.
- `NodeLog`: `node-log` (виртуальный список, хвост 500, автопрокрутка только внизу).
- Диалоги `src/main/proxies/dialogs/`: `SocksChooseDialog` (`socks-link`, `socks-apply-link`, `socks-open-manual`),
  `SocksManualDialog` (`socks-address`, `socks-port`, `socks-user`, `socks-pass`, `socks-ok`), `WireGuardDialog`
  (`wg-private-key`, `wg-public-key`, `wg-endpoint`, `wg-port`, `wg-psk`, `wg-allowed`, `wg-awg-text`, `wg-import`,
  `wg-paste`, `wg-export`, `wg-ok`), `OpenVpnDialog` (`ovpn-text`, `ovpn-load`, `ovpn-user`, `ovpn-pass`, `ovpn-keypass`,
  `ovpn-via`, `ovpn-save`, `ovpn-install`), `IpHistoryDialog` (`iphist-table`), `OnBridgeDialog` (`ob-source-{group|sets}`,
  `ob-set-{id}`, `ob-pool-{sid}`, `ob-pref-{sid}`, `ob-pref-auto`, `ob-drop`, `ob-advanced`, `ob-save`),
  `BridgeChoiceDialog` (классика), `MigrateDialog` (`ob-migrate-go`), `ConfBatchDialog` (`cb-drop`, `cb-pick`,
  `cb-row-{i}`, `cb-row-check-{i}`, `cb-row-name-{i}`, `cb-row-remove-{i}`, `cb-count`, `cb-add`), `SubscriptionWizard`
  (`sub-step`, `sub-url`, `sub-next`, `sub-back`, `sub-group-existing`, `sub-group-new`, `sub-start-after`, `sub-add`,
  `sub-result`), `ConfirmDialog` (удаление, защищённая ссылка, освободить порт).
- Общие (`src/main/shared/`): `SecretField` (маска •••, 👁 с явным запросом `/secret`, копирование без показа),
  `GlobeIcon` (idle/checking/ok/fail, красный 2 с), `StatusDot`, `Pager`.
- Кнопки заголовка "＋ Добавить SOCKS" / "📦 Пакет .conf" (оболочка): `hdr-add-proxy`, `hdr-conf-batch` - открывают действия этой вкладки.

---

## 8. Тест-сценарии e2e (sandbox) и опасности

Сценарии (`e2e/tests/ui.main.proxies.spec.ts`, pytest `backend/main_ui/test_proxies.py`):
1. Пагинация: 23 узла -> 3 страницы, кнопки disabled на краях, текст pagination_info; открытый узел остаётся открытым после правки.
2. Ярлык вкладки: флаг, #order, имя обрезано до 12, порт.
3. Старт/Стоп: stopped -> starting (кнопка disabled) -> running (текст "Работает: SOCKS5 :p | HTTP :p+10000") -> stop.
4. Старт без ссылки -> ошибка msg_url_required; неподдерживаемая схема (`vmess://`) -> msg_url_prefix_any.
5. Резерв: узел с `chain_reserve` -> Старт отказ с причиной, state reserved.
6. Rename / reorder: пустое имя -> показ по ремарке; order "-1" -> err_negative_order, "1,5" -> 1.5, узел переезжает на другую страницу.
7. Host/Port: у защищённого узла (route_lock) поля и System_Proxy disabled, снятие System_Proxy -> 409.
8. Killswitch: переключение, бейдж; verify у остановленного -> сообщение.
9. Флаги System/Work/Telegram/Bridge сохраняются; On-Bridge: OpenVPN-узел - disabled с причиной; включение создаёт служебную цепочку в sandbox settings.
10. Группы: отметить/снять, "Убрать из всех", новая группа (пустое и занятое имя - ошибки).
11. Upstream: VLESS-поле замаскировано, 👁 показывает только после запроса; вставка WG .conf в VLESS-поле переводит протокол; SOCKS ссылка (плохая - ошибка msg_socks_link_bad); SOCKS поля (порт 0 - ошибка); WG без ключей - ошибки; AWG-конфиг в WG-диалоге -> переключение; сводки без секретов и без сырого url при битой ссылке.
12. Apply на работающем -> рестарт; защищённый узел с новой ссылкой -> вопрос, "Нет" возвращает старую.
13. Удаление: последний узел - отказ; подтверждение; защищённый - отказ с причиной.
14. Глобус: checking -> ok (зелёный) / fail (красный 2 с -> серый); остановленный - fail сразу.
15. IP-история: таблица из фикстуры ip_history.json; пусто - ip_history_empty.
16. Лог: появление строк, хвост 500, автопрокрутка.
17. Пакет .conf: файлы/zip/текст -> строки, дубликат (тот же endpoint+ключ) и ошибка, галки, имя "(2)", нет портов -> ошибка без создания; в DOM нет ключей.
18. Подписка: мок-ответ base64 со смесью vless/vmess/битых -> счётчики; нет новых -> err_sub_no_links; новая группа; start_after.
19. Перенос On-Bridge: план (dry-run), выполнение в sandbox.
20. SSE: `proxies.status` меняет точку/текст без перезагрузки; `proxies.changed` перечитывает список.
21. Секреты: снимок DOM/сетевых ответов (кроме /secret, /export_conf) не содержит uuid/ключей из фикстур.

Опасно (в sandbox только моки, `"mock": true`):
| Опасность | Где | Как мокать |
|---|---|---|
| Запуск main.py/xray/mihomo/OpenVPN, скачивание xray | `start_async` 3164, `download_xray` 186 | мок-рантайм: таймер starting -> running, без процессов |
| Убийство процессов на порту | `free_port` 3039, force_port_takeover, `free_ports` | мок-ответ `{ok, message}`; в live - подтверждение |
| Сеть: geo, generate_204, утечка IP, туннельные пробы, подписка | geo_ip, `globe_probe`, `check_ip_leak`, `fetch_subscription` | фиктивные результаты; подписка - локальный фикстурный ответ (без внешней сети) |
| Остановка узла при "утечке" | `verify_killswitch` 1958 | мок |
| Запись instances.json / ip_history.json / server_health.json / runtime/.instance_*.json | save_all, ip_history.record | sandbox-копии в `PROTO_DATA_DIR`; в live писать instances.json **только хост** |
| Запись settings.json (proxy_groups, subscriptions, chains) | proxy_groups, subscriptions.record_subscription, chains_model | sandbox_settings.json (как у цепочек, stub settings_manager) |
| Файлы OpenVPN с паролями | `build_profile` -> instances/openvpn/<id>/ | sandbox-каталог; в live - через хост |
| winget install OpenVPN | openvpn_dialog.py:256 | в sandbox запрещено (409), в live - подтверждение |
| Chrome, тосты, .bat/.lnk в proxys/ и C:\MyFiles\Proxy | chrome_launch.launch / ensure_instance | мок `{ok, started}`; ensure_instance в sandbox не вызывать |
| Бэкапы onbridge_<ts> | onbridge_migrate.backup | sandbox-каталог |
| IPC 10199 рабочего хоста | все NODE_* | тесты не ходят на 10199; мок host_client или свой порт фейкового хоста |

---

## 9. Неясности и решения

1. **Запись instances.json в live.** Хост держит список в памяти и перезаписывает файл (`save_all`). Решение: все правки
   узлов - только новыми IPC-командами (NODE_SET, NODE_SET_URL, NODE_SET_OPENVPN, NODE_APPLY, NODE_ADD, NODE_ADD_BATCH,
   NODE_ADD_SUB, NODE_FREE_PORT, NODE_VERIFY_KS, NODE_GLOBE, NODE_LOG, NODE_DETAIL, NODE_BRIDGE_CHOICE). Без них live-веб-вид
   вкладки "Прокси" - только чтение + Старт/Стоп/Рестарт/IP/удаление/On-Bridge. Нужно решение основного агента: объём новых команд.
2. **Секреты.** В Tk: VLESS-поле замаскировано (show="•", 👁), но SOCKS-пароль, WG/AWG PrivateKey/PSK, текст .ovpn с
   inline-ключами, логин OpenVPN - открытым текстом; 📋 и "Копировать как .conf" кладут секреты в буфер; NODE_CONF отдаёт url.
   Сводки при ошибке разбора показывают **сырой url** (gui.py:1899/2003/2023, openvpn_dialog.py:47). Предложение: в вебе
   все секретные поля - `SecretField` (маска по умолчанию, раскрытие явным действием с отдельным запросом), формы
   редактирования приходят с замаскированными значениями (пустое поле = "оставить как есть"), сводки без отката на url,
   ответы API/логи бэкенда без url. Нужно решить: разрешать ли `/secret` и `/export_conf` вообще (локальный хост, но окно -
   pywebview; при доступе с другой машины - нет).
3. **Удаление ✕ на вкладке слабее, чем в Обзоре**: `close_instance` (3574) не проверяет защиту модом и резерв и не знает
   WorkSpace. NODE_DELETE строже. Решение: веб-вид использует логику `delete_proxies_flow` (WorkSpace: "Убрать из WorkSpace" /
   "Удалить полностью" / Отмена; защищённые - отказ). Для "Убрать из WorkSpace" нужна команда или запись workspaces
   (workspaces.set_proxy меняет cfg узла -> снова instances.json -> нужна IPC). Подтвердить.
4. **Host/Port без валидации** в Tk (любая строка, конфликт портов не проверяется, кроме take-over при старте). Веб-вид:
   валидировать 1..65535 и занятость другим узлом (+10000)? Это расхождение с Tk - решение пользователя.
5. **vmess / trojan / ss** нет ни в старте, ни в подписке. В задании упомянуты - в веб-виде не добавлять (только как
   "не поддерживается"), иначе это новая функция бэкенда vless2socks.
6. **Перетаскивание вкладок узлов** в Tk нет (порядок = order). Делать ли drag в вебе (тогда это PATCH order у соседей)?
   Предложение: не делать в фазе C, порядок - через "Номер".
7. **Автостарт / резерв как поля вкладки** отсутствуют. `autostart_configured_proxies` - мёртвый код. Ничего не переносить.
8. **Chrome/ярлыки**: generate_proxys.py / create_all_socket_launchers.py - разовые CLI (жёсткие пути C:\MyFiles) - не
   переносить. Кнопку "◎ Chrome" на вкладку добавить можно (в Tk её на вкладке нет) - решить.
9. **Статусы без push**: у хоста нет потока событий. Опрос NODE_LIST раз в ~1 с на 100+ узлов - нагрузка на GUI-поток
   хоста (`_ipc_on_gui`, `_node_dict` считает workspaces/ip_history на каждый узел). Варианты: облегчённый `NODE_STATES`
   (только sid/state/running/healthy/flag/ip) или NODE_EVENTS (long-poll). Решить.
10. **Лог узла** есть только в памяти Tk (500 строк), в файлы не пишется. Нужна NODE_LOG; строки лога могут содержать
    данные из stderr main.py - проверить, что main.py не печатает ссылку/ключи (не проверялось), бэкенд фильтрует `://...@`.
11. **Классический BridgeSetupDialog** нужен только узлам без служебной цепочки (переходная логика). Делать ли его в вебе
    или только кнопку "Перенести On-Bridge на цепочки"? Предложение: только перенос + OnBridgeDialog.
12. **OpenVPN профиль** пишется в `instances/openvpn/<global_id>/`, global_id известен только хосту -> сборка профиля
    на стороне хоста (NODE_SET_OPENVPN с содержимым файлов в JSON/base64). Установка OpenVPN через winget из веба - да/нет?
13. **"Сохранить и перезапустить"** на остановленном узле запускает его (а не просто сохраняет). Сохранить это поведение
    или разделить "Сохранить" и "Старт"? Предложение: как в Tk.
14. **Правки с вкладки, ещё не применённые**, в Tk попадают в файл при любом save_all (`get_config` читает виджеты: url,
    listen, killswitch). В вебе черновик формы живёт на клиенте до Apply - это сознательное расхождение (лучше), отметить в SPEC.
15. **Подписки**: обновления существующей подписки нет; GET /api/main/subscriptions показывать без пути URL (в нём токен).
16. **Пагинация по 10** - наследие Tk-ноутбука; в вебе возможен список-сайдбар с поиском вместо страниц. Оставить 10 для
    паритета или сделать список + поиск? Решить на фазе B.

---

### Сводка

- Элементы UI вкладки: ~55 (пагинация 3; вкладка узла ~50: статус 4, имя/номер 4, гео-карточка 6, host/port 3,
  killswitch 3, флаги 8, группа 1, протокол 5 радио + 5 карточек (14 элементов), Apply, лог).
- Меню: 2 своих (группы узла, ПКМ полей ввода) + справочно меню карточки Обзора (~17 пунктов).
- Диалоги: 16 (SOCKS выбор, SOCKS поля, WireGuard, AmneziaWG, OpenVPN, История соединений, Bridge классика, On-Bridge
  через цепочку, Перенос On-Bridge, Пакет .conf, Подписка (4 шага), Переименование, Номер, Подтверждение удаления,
  Защищённая ссылка, Новая группа) + 5 информационных окон (killswitch, освободить порт, резерв, ошибки).
- Новые IPC-команды хоста: NODE_DETAIL, NODE_LOG, NODE_SET, NODE_SET_URL, NODE_SET_OPENVPN, NODE_APPLY, NODE_ADD,
  NODE_ADD_BATCH, NODE_ADD_SUB, NODE_FREE_PORT, NODE_VERIFY_KS, NODE_GLOBE; опционально NODE_BRIDGE_CHOICE,
  NODE_STATES/NODE_EVENTS, NODE_WS_REMOVE (WorkSpace). Существующие покрывают старт/стоп/рестарт, IP-проверку, удаление,
  On-Bridge, перенос, показ узла, ссылку (NODE_CONF).
