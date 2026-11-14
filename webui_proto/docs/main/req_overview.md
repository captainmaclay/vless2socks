# req_overview - вкладка "Обзор" основного окна (фаза A)

Источник: `gui.py` (VlessApp), `overview_view.py`, `overview_filter.py`, `ordering.py`, `tab_drag.py`,
`proxy_groups.py`, `responsive.py`, `ip_history.py`, `geo_ip.py`, `proxy_watcher.py`, `auto_rotation.py`,
`workspaces.py`, `mod_cards.py`, `mod_nodes.py`, `vless2socks/ipc_server.py`. Номера строк - на 14.11.2026.
Тексты - ru из `i18n.py` (`TRANSLATIONS["ru"]`), ключ в скобках.

Важно для архитектуры: прокси (instances.json) живут **в памяти хоста** (`self.instances`, `ProxyInstance.cfg`),
хост пишет файл целиком в `save_all` (gui.py:13128). Любая запись веб-бэкенда в instances.json напрямую будет
затёрта следующим `save_all`. Поэтому все правки полей прокси - только через IPC хоста. settings.json хост читает с
кэшем по mtime (`settings_manager._snapshot`, settings_manager.py:110), но часть состояния держит в полях
(`watcher_enabled`, `watcher_targets`, `overview_view_mode`, вкладки групп) - внешняя запись в settings.json
этих ключей хостом не подхватывается без перерисовки/перечитывания (см. раздел 9).

---

## 1. Карта UI

Строится `_build_overview_tab` (gui.py:6776-6952), всё в `self.overview_frame`, сверху вниз:

```
Overview
├─ header (6781)
│  ├─ info_box: заголовок "Активные SOCKS5 туннели и гео-обзор" (overview_title; узкое окно: short_overview_title
│  │   "SOCKS5 туннели"), подзаголовок "Мониторинг всех настроенных SOCKS5 прокси, портов и стран внешнего IP"
│  │   (overview_subtitle; скрыт в раскладке MINI или если не влезает, _relayout 9780+)
│  └─ btn_box (справа или под заголовком, если не влезает)
│     ├─ [▶  Запустить все] (btn_start_all / short "▶ Все")            start_all 13084
│     ├─ [⏹  Остановить все] (btn_stop_all / short "⏹ Все")             stop_all 13097
│     └─ [🔄 Обновить все гео] (btn_refresh_all_geo / short "🔄 Гео")   refresh_all_geo 13105
├─ watcher_bar (_build_watcher_bar 9324)
│  ├─ [👁  Watcher] (watcher_btn) + [▾/▴] (стрелка меню) - склеены, цвет success/secondary по включённости
│  ├─ divider
│  └─ pills: "✈ TelegramProxy 2/3", "⚙ SystemProxy 1/1", "💼 WorkProxy …", "🌉 Bridge …", затем
│     "⟳ Auto-Rotation n/m" ИЛИ "◉ All n/m" ИЛИ по пилюле на выбранную группу "📁 <имя>" / WorkSpace "🗂 <имя>";
│     нет членов - "<icon> <label>  —" (watcher_refresh 9361, proxy_watcher.pills 270)
├─ view_bar (6810) [+ view_line2 - вторая строка для чипов групп, если не влезают]
│  ├─ сегмент [☰ Списком | 🗂 По группам] (view_list / view_groups; узко - только иконки) - MacSegmented 6830;
│  │   когда открыт чип группы - ни один сегмент не подсвечен (_style_view_mode_buttons 8879)
│  ├─ [⇅] сортировка по умолчанию (подсказка sort_default_on_tip / sort_default_off_tip) 6837
│  ├─ [⏷ Фильтр: все] / "⏷ {icon} {name} · {n}" (+" ⇣" при сортировке по типу) (ovf_btn_all / ovf_btn,
│  │   подсказка ovf_btn_tip) 6844
│  ├─ divider
│  ├─ чипы вкладок групп (MacTabChip): "📁 <группа>" или "<icon> <системная категория>", ✕ закрыть,
│  │   ПКМ - меню группы, drag-n-drop с анимацией (tab_drag.ChipReorder) _rebuild_group_tabs 9848
│  └─ [+ Группа] (btn_add_group_tab; узко "+") -> GroupTabPickerDialog 5367
├─ actions_bar (6864) справа налево:
│  ├─ [📁 Группы] (btn_groups) -> GroupsManagerDialog 5223
│  ├─ [☑ Выделить] (btn_select_mode, variant violet, "selected" когда режим включён) 10007
│  ├─ [✈ / иконка Telegram] копировать ссылку tg://socks общего порта Telegram 11177
│  └─ [🔗 Добавить подписку] (btn_add_subscription / short "🔗 Подписка") -> SubscriptionDialog (группа proxies)
├─ selection_bar (только в режиме выделения, 6895)
│  ├─ [Выделить все] (btn_select_all / short "☑ Все" / "☑")             10040
│  ├─ [Убрать выделение] (btn_clear_selection / "☐ Снять" / "☐")        10070
│  ├─ [🔎 Фильтр ▾] (btn_select_filter) -> меню "IP обновлён сегодня"   10060
│  ├─ метка "Выбрано: {count}" (lbl_selected / short "✓ {count}"); на 3 с - результат действия зелёным 10170
│  ├─ (справа) [📁 Добавить в группу ▾] (btn_move_to_group / "📁 В группу ▾" / "📁 ▾") -> меню массовых действий
│  ├─ [🗑 Удалить выбранные] (btn_delete_selected / "🗑 Удалить" / "🗑")
│  └─ mod_bulk_frame: кнопки bulk_actions секций модов (пока отмечены их карточки) 8707
└─ canvas (OverviewView, overview_view.py) + вертикальный скролл; колесо мыши - пока курсор над канвасом
   строки (render 7031-7142), типы моделей:
   ├─ TopologyModel (только вид без вкладки и вкладка "Профили"): "🧭 🖥 host ***.***.***.*** [👁] → 🌉 Bridge 1/2 · через мост: 3
   │   · прямой: 1 → vless2socks 5/6 → <topology модов, напр. Vendor C 2/3>   проверено 12:03" (_topology_row 8066)
   ├─ секции модов (SystemProfile и др., MOD_CARDS) - над списком при sp_pin_top (_mod_section_rows 8399)
   ├─ HintModel: подсказки (пусто, WorkSpace, группа пуста, мод не запущен/выключен)
   ├─ HeaderModel секции: иконка, имя (✎ / двойной клик - inline-переименование группы), "(N)" + note,
   │   [▶] [■] старт/стоп группы, [☑ Выделить группу]/[☐ Снять выделение группы] в режиме выделения
   └─ CardModel карточки прокси (_card_model 7225):
      [☐ чекбокс] ● точка  #order  Имя ✎  [бейджи…]                [▶ Старт|⏹ Стоп|⏳ ...] [📁] […] [◎ Chrome] [✎ Настроить]
                                 "<Тип> · SOCKS5: 127.0.0.1:1081  |  HTTP: 127.0.0.1:11081"  🌐 🇫🇮 Finland · 1.2.3.4 · 02.11.26 10:15 · 5 дн. без смены   🌉 :1191 · 5.6.7.8 · 03.11 10:15
```

Адаптивность (`_adaptive_rows` 9610, `_relayout` 9780, `responsive.variants` 162 / `icon_of` 156): строки "header",
"title", "view", "actions", "selection" укорачивают подписи (полная -> короткая -> иконка); карточки:
`OverviewView._pick_density` (overview_view.py:911) - короткие подписи кнопок (`short`: ▶ ⏹ ⏳ ◎ ✎) и/или кнопки
отдельной строкой под текстом.

---

## 2. Элементы: поведение, данные, условия

### 2.1 Шапка
| Элемент | Действие | Данные / побочные эффекты |
|---|---|---|
| Запустить все | `start_proxies_throttled(all)` 13020: до START_CONCURRENCY=12 одновременно, шаг 150 мс (403-405); пропуск запущенных/переходящих и **зарезервированных цепочкой** (лог "🔒 [Reserve] Не запускаются …") | рантайм; трей, счётчик шапки. Заметьте: НЕ ограничено WorkSpace (все `self.instances`) |
| Остановить все | `stop_async()` каждого `running or process` и не переходящего 13097 | без подтверждения (в отличие от ■ группы) |
| Обновить все гео | `check_geo_now()` каждого прокси **текущего WorkSpace** (`_scope_instances` 9669) 13105 | без сброса кэша geo_ip (TTL 300 с, geo_ip.py:24); у остановленных - "остановлен"; пишет ip_history.json |

### 2.2 Watcher bar
| Элемент | Действие | settings.json |
|---|---|---|
| [👁 Watcher] | вкл/выкл `set_watcher_enabled` 9130; вкл -> сразу `_watcher_tick` | `watcher_enabled` (proxy_watcher.ENABLED_KEY) |
| [▾] | выезжающее меню (Toplevel, topmost, анимация 7 шагов по 12 мс), закрытие - клик вне, Esc, повторный ▾ (9395-9524) | |
| меню: "⟳  Авто-ротация" (watcher_auto_rotation) + hint "{vless} + {awg}" + описание (watcher_auto_rotation_desc) | `toggle_auto_rotation` 9172; при включении `_auto_rotation_switched_on` 9186: prime набора, старт новых, вопрос **"Остановить {n} прокси вне пула Авто-ротации?"** (ar_stop_outside_title/confirm, Да/Нет) -> `stop_outside_pool` пачками по 6 через 300 мс | `auto_rotation_enabled`; числа `auto_rotation_vless_count` / `auto_rotation_awg_count` (меняются в Настройках); runtime/auto_rotation.json |
| меню: "◉  Все прокси" / "Все прокси {name}" (WorkSpace) + число прокси с URL | `toggle_watcher_target("all")` 9138 | `watcher_targets` |
| меню: секция "ФЛАГИ": текст "⚙ SystemProxy, 💼 WorkProxy, 🌉 Bridge и ✈ TelegramProxy — всегда …" (watcher_always) | не кликается | |
| меню: секция "ГРУППЫ": "📁  <группа>" + число (в WorkSpace - только группы, где есть его прокси); пусто - "Групп пока нет" | `toggle_watcher_target("group:<id>")`; при включённой Авто-ротации строки серые с "не действует при Авто-ротации" и клик **выключает ротацию** и возвращает сохранённый выбор с этой строкой (`pick_while_rotating`) | `watcher_targets` |
| меню: подсказка watcher_menu_hint | | |
| pills | только показ; цвет по состоянию ok/partial/down/none (PILL_COLORS 9352) | |

### 2.3 Вид, сортировка, фильтр, вкладки групп
| Элемент | Поведение | Хранение |
|---|---|---|
| Сегмент Списком / По группам | `set_overview_view_mode` 9046 -> перерисовка со сбросом скролла, счётчик шапки | `overview_view_mode`: "list" / "groups" / "group:<id>" (proxy_groups.py:18-21; невалидное -> "list"; устаревший "ws:<id>" мигрирует в scope WorkSpace 7067) |
| ⇅ | `toggle_sort_default` 8963: вкл - по #order (у профилей {L}), выкл - пользовательский drag-порядок `dnd_pos`. Подсветка: вкл - фон hover, текст blue | `sort_default` (ordering.SORT_DEFAULT_KEY), **общий с Пультом профилей** (ordering.py docstring) |
| ⏷ Фильтр | меню (2.3.1); при активном фильтре/сортировке кнопка подсвечена | `overview_filter` = `{"ref": ""\|"type:<proto>"\|"group:<id>"\|"set:<id>", "by_type": bool}` (overview_filter.py:4-7). Ссылка на удалённую группу/набор = "все", но хранится |
| "Включённые сверху" (в меню фильтра) | запущенные выше остальных, стабильно внутри частей; в виде "По группам" - внутри каждой группы | `running_first` (по умолчанию **true**, ordering.py:61) |
| Чип вкладки | клик - вид `group:<id>`; ✕ - закрыть (если активна - вид "По группам") 9895; ПКМ - меню группы (3.6) или меню приложений (3.5) для `sys:apps`; drag (порог 6 px, анимация 15 мс, ease 0.35, tab_drag.py:17-19) -> `_on_group_tabs_reordered` 9878 | `overview_group_tabs` [id] (пользовательские группы + системные категории; удалённые выкидываются, proxy_groups.py:332) |
| + Группа | GroupTabPickerDialog 5367: секции "СИСТЕМНЫЕ КАТЕГОРИИ" (Профили (SystemProfile), SystemProxy, TelegramProxy, WorkProxy, Bridge, Приложения), "ТИПЫ" (pick_type_categories: VLESS, WireGuard, AmneziaWG, SOCKS5, OpenVPN), "МОИ ГРУППЫ" постранично по 10 (GROUPS_PAGE_SIZE), числа членов, кнопка "Новая группа" (btn_new_group), "Открыть вкладки" (btn_open_group_tabs), "Отмена"; ПКМ по строке "Приложения" - меню приложений | -> `open_group_tabs(ids)` 9887 (+ переключение на последнюю) |

Системные категории - proxy_groups.py:37-61 (id `sys:profile`, `sys:system`, `sys:telegram`, `sys:work`, `sys:bridge`,
`sys:apps`, `sys:type-vless|wireguard|amneziawg|socks5|openvpn`). FLAG_CATEGORIES (с флагом) - system/telegram/work/bridge.

#### 2.3.1 Порядок карточек (render 7031)
1. пул = прокси текущего WorkSpace (`proxy_watcher.scope_ws()`, workspaces.members) или все;
2. `_overview_ordered` 8909: `ordering.sort_key(dnd_pos, order, sort_default, global_id)`;
3. `_overview_filtered` 8969: фильтр (`overview_filter.apply`) + по типу (TYPE_ORDER) + `running_first`;
4. раскладка по виду:
   - вкладка `sys:profile`: топология + секции модов с key `sys:profile` (standalone; пусто - "Моды не установлены");
   - вкладка `sys:apps`: подгруппы приложений (`_apps_section_rows` 10260; заголовок "Приложение1 › Discord · VLESS",
     note "<sys> · автоподъём/без автоподъёма", **fixed_order** - без drag); пусто - "Добавьте приложение в моде «Приложения»";
   - вкладка другой системной категории: заголовок + члены (`in_system_category`); пусто - system_category_empty_hint;
   - вкладка группы: заголовок + члены; пусто - "Пусто — назначьте прокси кнопкой 📁 на карточке";
   - "По группам": [секции модов, если `sp_pin_top`] + [hint WorkSpace "🗂 {name} · прокси: {n}"] + `proxy_groups.partition`
     (каждая группа, в т.ч. пустые; прокси в нескольких группах - в каждой; затем "Unsorted"; в WorkSpace - только
     группы с членами) + подгруппы приложений с прокси;
   - "Списком": [секции модов] + [hint WorkSpace] + все карточки с бейджем "📁 <группы через запятую>".
   - нет прокси и групп - "Нет настроенных SOCKS5 прокси. Нажмите «＋ Добавить SOCKS» для добавления." (empty_overview, крупно).
   Топология - в виде без вкладки (list/groups) и на вкладке `sys:profile`.

### 2.4 Actions bar
| Элемент | Поведение |
|---|---|
| 📁 Группы | GroupsManagerDialog 5223: список групп по 10/стр (◀ ▶, "groups_page_info"), "N прокси" (group_proxy_count), ✎ переименовать (prompt_rename_group 11015), 🗑 удалить (delete_group_flow 11092), "Новая группа", "Закрыть", Esc. Пусто - groups_empty |
| ☑ Выделить | режим выделения вкл/выкл 10007: сбрасывает выделение (и карточек модов), показывает/прячет selection_bar, чекбоксы на карточках, кнопки "Выделить группу" в заголовках |
| ✈ Telegram | `telegram_proxy.build_tg_socks_url()` -> буфер, статус-бар "📋 url", messagebox "Ссылка для Telegram скопирована в буфер обмена:\n{url}" (msg_tg_link_copied) 11177 |
| 🔗 Добавить подписку | `open_subscription_dialog` 12934 (диалог - группа proxies) |

### 2.5 Selection bar
| Элемент | Поведение | disabled |
|---|---|---|
| Выделить все | все прокси открытого вида (WorkSpace / вкладка группы / категории, `_visible_instances` 10029) + все видимые карточки модов с `select` | |
| Убрать выделение | очистить | |
| 🔎 Фильтр ▾ | меню: "🗓 Выбрать: IP обновлён сегодня" / "⚠ Выбрать: IP не обновлён сегодня (скорее всего нерабочие)" - по `ip_history.entry(port).last_ok_at` == сегодня (локальная дата) 10046-10058; **заменяет** выделение | |
| Выбрано: N | N = прокси + карточки модов | |
| 📁 Добавить в группу ▾ | меню 3.3 | нет выделенных прокси |
| 🗑 Удалить выбранные | `delete_proxies_flow` 10703 (3.8) | нет выделенных прокси |
| bulk-кнопки модов | `_mod_section_action(mod, action, selected keys)`; enabled при `enabled && n >= min_selected` | |

Выделение - в памяти (не сохраняется), сбрасывается при смене WorkSpace (10564) и для удалённых прокси.

### 2.6 Карточка прокси (CardModel, _card_model 7225; отрисовка overview_view.py:931)
| Поле | Источник / правило | Клик |
|---|---|---|
| чекбокс | только в режиме выделения; `inst in _selected` | переключить (`_on_card_selected` 10022), обновление на месте без перерисовки (`_sync_selection_in_place` 10093) |
| ● точка | transitioning -> yellow; running && healthy -> green; running && !healthy -> yellow; иначе red. Отдельного цвета "ошибка" нет | |
| #order | `#format_order(order)` (gui.py:663; дробные 1.5) | клик -> диалог "Изменение номера порядка" (reorder_proxy_title/prompt), "," -> "."; <0 - "Номер порядка не может быть отрицательным (минимум 0)."; не число - err_invalid_number (`prompt_reorder_proxy` 11428 -> `set_order` 1181: sort_instances, save_all) |
| Имя | `get_display_name` 1191: cfg name, иначе для порта 1015 "System Proxy", иначе remark из URL | ✎ или **двойной клик** -> "Переименование прокси" / "Введите новое название для прокси (порт {port}):" (11400 -> `set_name` 1201, strip, пустое = имя из URL). Служебное имя sid не меняется |
| бейджи (по порядку) | " 🛡️ KS " (cfg killswitch, green); бейджи модов (MOD_NODE_TAGS badges, цвет палитры мода); " 💼 Work_Proxy " (teal); " ✈️ TelegramProxy " (peach); " ⟳ АР " (auto-rotation вкл и прокси - член набора, green); цепочка/On-Bridge: `chain_bridge_badge()` " ⛓ On-Bridge · <мост> :<port> " (blue, **клик** -> OnBridgeDialog/мод Цепочки, 4120) ИЛИ " 🌉 Bridge " (мост) ИЛИ классический " ↪ On-Bridge → :<via> " / " ↪ On-Bridge · прямой " (yellow) / " ↪ On-Bridge "; " 🔒 резерв цепочки <name> " (peach, **клик** -> мод Цепочки FOCUS на цепочку, 4293); " 📁 <группы> " (только вид "Списком") | бейджи, не влезшие по ширине, не рисуются |
| строка портов | `overview_filter.ports_text` 95: "<Тип> · SOCKS5: host:port  \|  HTTP: host:http_port" или вместо HTTP - label модов (напр. "SystemProfile: Profile-6") | |
| 🌐 глобус | цвет: green - IP подтверждён в этом запуске (`ip_view().confirmed`), gray - нет, red 2 с после неудачной ручной проверки (globe_check.FAIL_MS=2000); во время проверки - крутящееся колесо | **клик** -> `_globe_check_node` 7189: GET http://www.gstatic.com/generate_204 через SOCKS5 узла (globe_probe 4573, ≤8 с); успех - `_ip_confirmed_at=now`, лог "🌐 [Проверка] <имя> :port: доступен"; неудача - "нет связи"/"узел остановлен" |
| geo | `geo_text_of` 4555: "<флаг> <страна> · <IP> · <dd.mm.yy HH:MM> · <N> дн. без смены"; IP текущей проверки или последний подтверждённый из ip_history; цвет yellow если страна известна, иначе muted | **клик** (если есть IP) -> IP в буфер, лог и статус "📋 ip - Скопировано!" (`copy_proxy_ip` 7144) |
| 🌉 bridge part | только On-Bridge/едет по цепочке (`shows_bridge` 4595): иконка green если IP моста подтверждён в этом запуске, иначе gray; текст `bridge_summary` 4423 ":1191 · 5.6.7.8 (:1192) · 03.11 10:15" / "прямой" / "IP моста не проверен" | **клик** -> цепочка (мод/OnBridgeDialog) или BridgeSetupDialog (`_bridge_click_of` 7403) |
| [▶  Старт] / [⏹  Стоп] / [⏳ ...] | `toggle_async` 3031; во время перехода disabled; зарезервированный цепочкой - messagebox "<имя>: <причина>.\nПока цепочка держит этот выход, прокси нельзя запустить." (`_tell_reserved` 4278). Ширина фиксирована по самой широкой подписи | |
| [📁] | меню групп карточки (3.7) | |
| […] | меню служебных имён (3.1) | |
| [◎ Chrome] | `open_chrome_for` 7447 -> в фоне `chrome_launch.ensure_instance(port)` + `launch(port, None, label)` (проверка IP + тост); ошибка - лог и тост (кроме "проверка IP") | |
| [✎ Настроить] | `_jump_to_instance(idx)` 11167: вкладка "Прокси", страница PAGE_SIZE, вкладка узла | |
| ПКМ | контекстное меню карточки (3.4) | |
| drag | перетаскивание внутри секции (2.8) | |

### 2.7 Заголовок секции (HeaderModel, _header_model 9913)
- иконка (📁 / иконка категории / мода), имя; "Unsorted" (group_unsorted) с иконкой 📂;
- inline-переименование только у пользовательских групп: ✎ или двойной клик -> Entry поверх имени (overview_view.py:1149):
  Enter / KP_Enter - сохранить, Esc - отмена, уход фокуса/клик вне - сохранить; ошибка имени (пусто / занято,
  `proxy_groups.GroupNameError`, MAX_NAME_LEN=40) при Enter - messagebox "Группа «{name}» уже существует." /
  "Название группы не может быть пустым." и редактор остаётся; при уходе фокуса - отмена;
- "(N)" + note; [▶] старт группы (`start_group` 9970, throttled, без зарезервированных), [■] стоп группы
  (`stop_group` 9979): если среди запущенных есть SystemProxy - **подтверждение** "Остановка группы" /
  group_stop_system_confirm (сессии Claude оборвутся); кнопки всегда активны (заголовок не перерисовывается на каждое изменение);
- в режиме выделения у непустой секции: [☑ Выделить группу] / [☐ Снять выделение группы] (toggle_group_selection 10075);
- ПКМ: меню группы (3.6) / приложений (3.5); системные категории и Unsorted - без меню.

### 2.8 Drag-and-drop карточек (overview_view.py:750-830, gui.py on_card_reorder 8923)
- нажатие на карточку не на кнопке/бейдже/IP/глобусе; порог 6 px; карточка следует за курсором, синяя линия места,
  автоскролл у краёв; только внутри своей секции; в секции < 2 карточек и в fixed_order (приложения) - нет drag.
- Drop прокси: если `sort_default` был вкл - выключается; при `running_first` перевод в пользовательский порядок
  (`ordering.drop_order`); `ordering.reorder` даёт `dnd_pos` 0,1,2… **всем** прокси (видимые + остальные после) ->
  cfg `dnd_pos` в instances.json (`save_all`), лог "📦 порядок карточек сохранён (drag and drop)".
- Drop в секции мода: `reorder_action` мода с ключами карточек; нет action - откат.

### 2.9 Топология (_topology_row 8066)
Стадии: "🖥 host" (IP хоста, по умолчанию маска `***.***.***.***` HOST_IP_MASK 409; "проверка..." пока не измерен; глаз
👁/🙈 - показать/скрыть только на сессию, не сохраняется 8124); "🌉 Bridge up/всего · через мост: N · прямой: N" (цвет:
muted нет мостов; red нет живых и есть On-Bridge; yellow есть прямые или не все мосты живы; green); "vless2socks
healthy/running" (green все здоровы, иначе yellow); по стадии на секцию мода с `topology` (ok/всего, цвета muted/green/red/yellow).
Note "проверено HH:MM". Кнопки нет (button=None).

### 2.10 Секции модов на Обзоре (MOD_CARDS, 8344-8725; контракт MODS_CONTRACT.md Stage 3)
- данные: live push мода или кэш (`mod_cards.CardsStore`, runtime root); не live -> подсказка "{name} не запущен: данные на HH:MM"
  (mod_stale_hint) и кнопка "▶ Запустить" (mod_start -> `open_mod`), выключен - "{name} выключен";
- заголовок секции: icon, name, count_text, кнопка секции (`button`), hint (`hint_always`);
- карточка мода: order_text (клик - order_action), name (✎/двойной клик - rename_action), бейджи мода (клик - action,
  двойной клик - inline-правка `edit`, `validate:"ip"` - "sp_err_bad_ip"), кнопки мода, `select` - чекбокс в режиме выделения;
  **узловая часть живьём** от узла на `node_port` (`_node_card_part` 7351): точка (red нет узла/нет выхода
  `_upstream_failures >= SELF_RECOVERY_FAIL_THRESHOLD`), строка "<node_label>: <узел> :port · ⛓…/↪…/🔒… · нет выхода"
  или "не закреплён" / "нет прокси на порту :port" / no_node_text, geo, глобус, bridge;
- действия kind "mod" -> `ACTION {"card","id","args"}` на control-порт мода (в фоне, мод запускается при необходимости,
  не повторяется 8595-8630); kind "host" -> `node.copy_ip`, `node.bridge_setup`, `node.show` (порт), `view.section` (key) 8556;
- ПКМ по карточке мода - её `context_action` с координатами (нет - меню нет).

---

## 3. Контекстные меню и диалоги

Все `tk.Menu` из задания, кроме 1605, относятся к Обзору:

| Строка | Меню | Вкладка |
|---|---|---|
| 7426 | "…" служебные имена (show_service_names) | Обзор |
| 9008 | меню фильтра (open_overview_filter_menu) | Обзор |
| 10197 | "📁 Добавить в группу ▾" выделения (_open_bulk_group_menu) | Обзор |
| 10283 | фабрика меню приложений (_apps_menu) -> подменю карточки 10286 и меню категории 10302 | Обзор (+ GroupTabPickerDialog) |
| 10407 | ПКМ карточки прокси (_open_card_context_menu) | Обзор |
| 10493 | фабрика меню WorkSpace (_ws_menu) -> подменю 10529/10544, фильтр выделения 10060, **меню WorkSpace шапки окна 10592** | Обзор + шапка главного окна (группа settings-misc) |
| 10681 | ПКМ заголовка секции / чипа группы (_open_group_context_menu) | Обзор |
| 10956 | кнопка 📁 карточки (_open_group_menu) | Обзор |
| 1605 | `group_menu` - Menubutton групп на странице узла | **Прокси** (группа proxies) |

Прочие меню вне задания: выезжающее меню Watcher (Toplevel 9401, Обзор), меню "RestartServices" шапки окна
(toggle_restart_services_menu ~13170, главное окно), меню трея (13608, settings-misc).

### 3.1 "…" служебные имена (7413-7436), у курсора
- "Служебное название (неизменное): Proxy-N" (sid_service), "Название (ваше, изменяемое): <имя>", "Порт: :1081",
  затем ссылки модов (`links` MOD_NODE_TAGS, напр. "SystemProfile: Profile-6"); клик - копировать значение
  (часть до " (") в буфер (`_copy_text` 7438);
- разделитель, неактивная подсказка "Клик по строке - копировать. Связи - по служебному названию." (sid_hint).

### 3.2 Фильтр (9003-9038), под кнопкой
- "✓ " у текущего; "Все прокси (N)" (ovf_all);
- секция "Тип подключения" (ovf_types): "🔷 VLESS (n)", "🐉 WireGuard", "🛡 AmneziaWG", "🧦 SOCKS5", "🔐 OpenVPN", "❔ Другие" (если есть);
- секция "Группы": "📁 <группа> (n)" или "Группы: групп пока нет";
- секция "Избранное (цепочки)": "★ <набор> (n)" (наборы `chains_model` sets: член = sid в proxies и тип в types) или "…: наборов избранного пока нет";
- разделитель; "✓ Сортировать по типу" (ovf_sort_type); "✓ Включённые сверху" (ovf_running_first).
Подсчёты - по **всем** прокси (не WorkSpace). Выбор сохраняется и перерисовывает со сбросом скролла.

### 3.3 "📁 Добавить в группу ▾" выделения (10192-10235)
- "📁 <группа>" для каждой группы; если все выбранные уже в ней - disabled + "(все выбранные уже здесь)";
  -> `add_selected_to_group` 10154 (только ссылки, cfg groups), вспышка "Добавлено в «{name}»: {added}, уже были там: {already}";
- "➕ Новая группа…" -> prompt "Создать новую группу для выбранных прокси ({count} шт.).\nНазвание группы:" с
  предложением "Группа N" (suggest_group_name 10992), повтор при ошибке имени;
- "🌉 Bridge: включить/выключить у выбранных ({n})" (`_set_bridge_many` 7646 -> `set_bridge_node`: перезапуск On-Bridge, `_on_bridges_changed`);
- "⛓ On-Bridge через цепочку: включить/выключить у выбранных ({n})" (`_onbridge_set_many` 7757: служебная цепочка в settings
  "chains", мосты пропускаются, OpenVPN - отказ `onbridge_refusal`; результат {changed, errors}; REFRESH моду Цепочки);
- "⛓ Перенести On-Bridge на цепочки ({n})…" - только если есть классические On-Bridge (`_onbridge_classic_count` 7933) -> MigrateDialog (план + подтверждение, бэкап instances+settings) 7943;
- "🌐 Check IP у выбранных ({n})" (`_check_ip_many` 7553: сброс geo-кэша, только запущенные); "🌐🌉 Check IP + Bridge у выбранных" - если среди выбранных есть On-Bridge;
- каскад "🗂 WorkSpace у выбранных ({n})" -> подменю 3.9.

### 3.4 ПКМ карточки прокси (10395-10490)
1. заголовок - имя (disabled); разделитель;
2. ☑ "🛡️ Killswitch" (cfg killswitch; `set_killswitch` 1905: сохранить, при вкл и запуске - проверка утечки);
3. ☑ "⛓ On-Bridge через цепочку" (галка = есть служебная цепочка); disabled для моста или с причиной "⛓ On-Bridge через цепочку - {why}" (OpenVPN);
4. "🌐 Check IP";
5. каскад "📦 Приложения" (3.5a);
6. если On-Bridge: "🌐🌉 Check IP + Bridge", "🌉 Настройка bridge…" (OnBridgeDialog / BridgeSetupDialog - группа proxies);
7. если классический On-Bridge без цепочки: "⛓ Перенести On-Bridge на цепочки ({n})…";
8. каскад "🗂 WorkSpace" (3.9);
9. разделитель, "Системные категории" (disabled), ☑ "⚙ SystemProxy", "✈ TelegramProxy", "💼 WorkProxy", "🌉 Bridge"
   (сеттеры `set_system_proxy` 1005 - снятие запрещено при route lock мода -> messagebox; `set_telegram_proxy` 1141,
   `set_work_proxy` 1019, `set_bridge_node` 3984) + после: watcher_refresh, перерисовка, `_watcher_tick`;
10. пункты меню модов (MOD_NODE_TAGS `menu`, после разделителя; kind "mod" получает [port, x_root, y_root]) 8263;
11. разделитель, "Мои группы" (disabled), ☑ "📁 <группа>" (`set_group_membership`), "➕ Новая группа…" (создать и добавить);
12. разделитель, "🗑 Удалить прокси…" (красным) -> 3.8.
ПКМ по карточке мода - `context_action` мода (2.10).

### 3.5 Меню приложений
a) подменю карточки (10286): "<title> (#<позиция>)" для каждой подгруппы, где есть прокси (клик - открыть мод на приложении,
   FOCUS до 30 попыток по 0.3 с), иначе "Не входит в приложения" (disabled); разделитель; "Открыть «Приложения»".
b) меню категории (10302; ПКМ чипа/заголовка `sys:apps`/`apps:*`, строки пикера): "📦 Приложения" (disabled), разделитель,
   "<instance> › <app> (<n>)" и под ним "      <proto>: <n>" на подгруппу (клик - мод на приложении), "Приложений пока нет",
   разделитель, "Открыть «Приложения»". Мод не установлен - лог/статус "мод «Приложения» не установлен".

### 3.6 ПКМ заголовка секции / чипа (10672)
"📁 <группа>" (disabled), разделитель, "✎ Переименовать группу…" (prompt_rename_group 11015, диалог с повтором),
"🗑 Удалить группу…" (красным, delete_group_flow), разделитель, каскад "🗂 WorkSpace" (группа в WorkSpace, 10544).

### 3.7 Кнопка 📁 карточки (10952)
☑ "📁 <группа>" (несколько можно), разделитель, "📂 Убрать из всех групп (Unsorted)" (`clear_groups` 1233), "➕ Новая группа…".

### 3.8 Удаление прокси (delete_proxies_flow 10703)
- показан WorkSpace -> диалог из трёх кнопок (`_ask_ws_remove` 10715): текст ws_remove_confirm (список до 15 "• имя (:порт)", "… +N"),
  [Отмена] / [Удалить полностью] (красная) / [Убрать из WorkSpace] (синяя, Enter); Esc/закрытие - отмена.
  "Убрать" -> `workspaces.remove_proxy` (исключение, даже если прокси пришёл через группу); "Удалить полностью" -> 2-й шаг без вопроса;
- `_delete_everywhere` 10773: защищённые модами (`protected`, напр. закреплён за SystemProfile) -> showerror со списком и
  отказ целиком; удаление всех -> "Нельзя закрыть последнюю вкладку" (msg_cannot_close_last); иначе askyesno
  "Удаление прокси" / "Удалить эти прокси безвозвратно ({count} шт.)? …" -> `_remove_instances` 11145 (save_all,
  перерисовки, остановка процессов в фоне, пул Telegram).
  Различие с IPC NODE_DELETE: тот ещё отказывает зарезервированным цепочкой (13876).

### 3.9 Подменю "🗂 WorkSpace" (10529 / 10544)
☑ "🗂 <WorkSpace>" - галка если все прокси в нём (`workspaces.contains`); вкл -> `set_proxy`, выкл -> `remove_proxy`;
для группы - `workspaces.set_group`; разделитель; "+ Новый WorkSpace с этим" (`workspaces.create` + добавить). Лог "🗂 [WorkSpace] …".

### 3.10 Диалоги удаления группы (delete_group_flow 11092)
askyesno "Удаление группы" / "Вы уверены, что хотите удалить группу «{name}»?" -> пустая: удалить сразу; иначе выбор
(`_ask_choice`): [🗑 Удалить вместе со всеми прокси] (red) / [📂 Удалить только раздел, прокси → в Unsorted] (blue) / [Отмена];
"вместе" -> для эксклюзивных (только в этой группе) askyesno del_group_proxies_confirm (+ del_group_shared_kept: прокси
в других группах только покидают её); всегда `workspaces.drop_group`, `on_groups_changed` 11033 (вкладки, нормализация
watcher_targets, закрытие меню Watcher).

### 3.11 Прочие диалоги с Обзора
GroupTabPickerDialog (5367), GroupsManagerDialog (5223), SubscriptionDialog (5585, proxies), BridgeSetupDialog (5026, proxies),
OnBridgeDialog / MigrateDialog (onbridge_dialog.py, proxies), WorkspaceCreateDialog (4882, шапка окна), askstring
переименования/порядка, messagebox Telegram, вопрос Авто-ротации.

---

## 4. Фоновое поведение

| Что | Период / триггер | Где | Влияние на Обзор |
|---|---|---|---|
| Перерисовка | `refresh_overview` 7014 склеивает вызовы в один `after_idle` | | полный rebuild моделей |
| Точечное обновление карточки | `update_overview_card` 6954 -> `_flush_card_updates` 6979 (idle); если сменился running при `running_first` - полный refresh | статусы, geo, globe | |
| Опрос здоровья | `status_poll_interval_s` (по умолчанию 5 с, границы STATUS_POLL_MIN/MAX) `_start_status_sweep` 14169: `check_health_sync(0.6)` в пуле 16 потоков + `server_health.check_pool` | -> `_apply_poll_results` ~14328: `apply_health_status`, отчёт Telegram, `_restart_failing_telegram`, `_check_network_route` (каждые 10 с), `_watcher_tick` | точки, pills |
| Housekeeping | `_poll_loop` каждые 4 с 14229 | автобэкап, топология (каждые 120 с, TOPOLOGY_PERIOD_S 410 -> `bridge.fetch_host_ip`), `_tagged_upkeep` (180 с: свежая проверка IP узлов keep_fresh модов + ротация мостов) | топология, geo |
| Watcher | `_watcher_tick` 9105 после каждого опроса: `Reviver.due` (паузы `reconnect_intervals`) -> throttled start, Telegram dispatcher self-check 5/60 с | | pills, точки |
| Авто-ротация | первый тик 20 с, затем 30 с (auto_rotation.py:68-69) `_auto_rotation_tick` 9255 (план в фоне) -> `_auto_rotation_apply` 9285 (drop/promote/stop/start) | runtime/auto_rotation.json | бейдж "⟳ АР", pill |
| Гео после старта | `check_geo_now` после каждого старта (ProxyInstance) | ip_history.json | geo, глобус |
| Ручная проверка глобуса | поток ≤8 с, состояние per port `_globe_checks` | | спиннер, red 2 с |
| Моды | IPC MOD_CARDS / MOD_NODE_TAGS (моды пушат ~15 с) -> refresh; `_mod_watch` каждые 5 с пока мод live (live<->stale) 8352 | runtime cache | секции, бейджи, label |
| IPC REFRESH | `_refresh_views` 8667: стиль ⇅, refresh, REFRESH модам, route locks | | |
| Мосты | `_on_bridges_changed` 7528, `_on_bridge_up` 7594 (повтор 5 с), `_on_bridge_down` 7620 | | бейджи On-Bridge |
| Счётчик шапки | `_update_header_stats` 13134 "Вкладок: {total} \| Активных: {running}" (WorkSpace) | | (шапка окна) |

Что пишется:
- **settings.json**: `overview_view_mode`, `overview_group_tabs`, `proxy_groups` [{id,name}], `overview_filter`, `sort_default`,
  `running_first`, `watcher_enabled`, `watcher_targets`, `auto_rotation_enabled`, `workspaces` (create/rename/delete/set_group),
  `workspace_current` (scope, шапка), `chains` (служебные цепочки On-Bridge); читаются `sp_pin_top`, `status_poll_interval_s`,
  `reconnect_intervals`, `auto_rotation_*_count`, `apps`, `chains.sets`.
- **instances.json** (только через хост): `name`, `order`, `dnd_pos`, `killswitch`, `system_proxy`+`System_Proxy`,
  `work_proxy`+`Work_Proxy`, `telegram_proxy`+`TelegramProxy`, `bridge`, `on_bridge` (классика, гасится при переносе),
  `groups` (legacy `group` удаляется), `workspaces` / `workspaces_excluded` (workspaces.py:22-25), `sid` (ensure_proxy_sids).
- **ip_history.json** (каждая проверка IP), **runtime/auto_rotation.json**, бэкап при переносе On-Bridge.

---

## 5. Источники данных и действия

### 5.1 Что уже есть в IPC хоста (127.0.0.1:10199, строка -> одна строка ответа)
Команды без аргументов (ipc_server.py:212-237): `SHOW` -> "OK" (показать окно), `RESTART` -> "OK" (`restart_all` 13090:
горячий перезапуск запущенных, throttled), `REFRESH`/`UPDATE_CLAUDE`/`UPDATE_VENDOR_C` -> "OK" (`_refresh_views`), `PING` -> "PONG".
Команды с аргументами (ipc_server.py:60-65, `_ipc_on_command` 13844, `_ipc_node_command` 8780), ответ - JSON:

| Команда | Ответ | Годится для Обзора |
|---|---|---|
| `NODE_LIST` | `{"ok":true,"nodes":[_node_dict]}` (8745): sid, port, listen, name, order, running, healthy, transitioning, system_proxy, work_proxy, telegram_proxy, bridge, bridge_node, on_bridge, ip, country, flag, proto, server_key, key_hash, groups, workspaces, ip_shown, ip_at, ip_confirmed, on_bridge(shows), bridge{via,ip,at,port,name,confirmed,direct,summary}, chain_bridge, onbridge_chain, reserved{chain,name} | основа карточек. Нет: killswitch, dnd_pos, http_port, stable_days, бейджи/label/links/menu/protected модов, член АР, no_egress, globe state, chain_bridge_badge-текст, onbridge_refusal, listen host |
| `NODE_START <port>` | `{"ok":true,"running":bool}`; резерв -> `{"ok":false,"error":"<причина>","port"}` | ▶ (без throttling) |
| `NODE_STOP <port>` | `{"ok":true,"running"}` | ⏹ |
| `NODE_RESTART <port>` | то же | - |
| `NODE_CHECK_IP <port> [bridge]` | `{"ok":true}` / error "node stopped", "node is not On-Bridge", "no such node" | Check IP / + Bridge (= `_check_ip_many`, со сбросом кэша) |
| `NODE_SHOW <port>` | показывает **Tk-окно** и вкладку | не для веба (✎ Настроить -> своя вкладка Прокси) |
| `NODE_BRIDGE_SETUP <port>` | открывает **Tk-диалог** | не для веба (диалог - группа proxies) |
| `NODE_SET_ON_BRIDGE <sid> <0\|1>` | `{ok, sid, port, on_bridge, chain, running, restarting:false}` / error "node is a bridge", причина OpenVPN | ⛓ On-Bridge через цепочку (по одному; массово - цикл) |
| `ONBRIDGE_MIGRATE [--dry-run]` | `{ok, dry_run, plan, backup, chain, skip}` / `{ok, dry_run:false, plan, backup, done, skip, errors}` | "Перенести On-Bridge…" (dry-run = план для подтверждения) |
| `NODE_DELETE <sid>…` | `{"ok":true,"deleted":[sid],"refused":[{sid,reason}]}` / `{"ok":false,"error":"cannot delete the last proxy","refused"}` | 🗑 полное удаление (без диалога; подтверждение - в вебе). Отказывает защищённым И зарезервированным |
| `NODE_CONF <sid>` | `{ok,sid,name,proto,url}` - **ссылка с секретами** | не нужен Обзору, не проксировать |
| `NODE_RESERVE`, `NODE_CHAIN_BRIDGE` | команды мода Цепочки | не нужны Обзору |
| `MOD_HELLO`/`MOD_LIST` | список модов (`mod_host.ipc_reply`) | статус модов секций |
| `MOD_CARDS`, `MOD_NODE_TAGS` | пуши модов (write) | только читать нельзя - нужна новая команда |
| `SERVICES_RESTART <wsl\|work\|system\|telegram>` | `{ok, started}` | не Обзор (шапка) |
| прочие имена | `_ipc_on_other` 8868: relay `IPC <line>` моду из manifest `ipc_commands` (30 с), иначе UNKNOWN | - |
Все узловые команды выполняются на Tk-потоке (`_ipc_on_gui` 8727, ожидание 15 с -> `{"ok":false,"error":"gui busy"}`).

### 5.2 Действия Обзора -> IPC
| Действие Tk | Функция (файл:строка) | Есть IPC? | Нужно |
|---|---|---|---|
| Состояние карточек, групп, вкладок, топологии, pills, секций модов | render 7031, _card_model 7225, _topology_row 8066, proxy_watcher.pills, _mod_sections 8378 | частично (NODE_LIST) | **новая `OVERVIEW_STATE`** |
| ▶/⏹ карточки | toggle_async 3031 | NODE_START/STOP | - |
| Запустить все / ▶ группы | start_proxies_throttled 13020 | нет (NODE_START в цикле обходит throttling и лог резерва) | **новая `NODES_START`** |
| Остановить все / ■ группы | stop_all 13097 / stop_group 9979 | NODE_STOP в цикле - допустимо | желательно `NODES_STOP` (одна команда) |
| Обновить все гео | refresh_all_geo 13105 | NODE_CHECK_IP в цикле (со сбросом кэша, только запущенные - на практике то же) | можно без новой; или `NODES_CHECK_IP` |
| Check IP / + Bridge (одна/много) | _check_ip_many 7553 | NODE_CHECK_IP | - (массово - цикл) |
| 🌐 глобус | _globe_check_node 7189 | нет | **новая `NODE_GLOBE <port>`** (иначе зелёный цвет хоста не меняется) |
| Переименовать, # порядка, Killswitch, флаги System/Telegram/Work/Bridge, группы прокси, "Убрать из всех групп" | set_name 1201, set_order 1181, set_killswitch 1905, set_*_proxy, set_bridge_node 3984, set_group_membership 1221, clear_groups 1233 | нет | **новая `NODES_SET <json>`** |
| Добавить выделенные в группу | add_selected_to_group 10154 | нет | `NODES_SET` (add_group) с ответом added/already |
| Bridge у выбранных | _set_bridge_many 7646 | нет | `NODES_SET {bridge}` |
| On-Bridge через цепочку (1/много) | _onbridge_set_many 7757 | NODE_SET_ON_BRIDGE | - |
| Перенос On-Bridge | _onbridge_migrate 7954 | ONBRIDGE_MIGRATE | - |
| Drag-n-drop | on_card_reorder 8923 | нет | **новая `NODES_REORDER <json>`** |
| Группы: создать / переименовать / удалить (только раздел / с прокси) | proxy_groups.create_group 172 / rename_group 180, delete_group_flow 11092 | нет | **новая `GROUPS <json>`** (хост: on_groups_changed, нормализация watcher_targets, удаление с прокси) |
| Вкладки групп: открыть / закрыть / порядок | open_group_tabs 9887 / close_group_tab 9895 / _on_group_tabs_reordered 9878 | нет | settings.json; см. 9 (свои или общие) |
| Вид / фильтр / ⇅ / включённые сверху | set_overview_view_mode 9046, set_overview_filter 9040, toggle_sort_default 8963 | нет | settings.json; см. 9 |
| WorkSpace прокси / группы, новый WorkSpace | _ws_set_proxies 10502, _ws_set_group 10515, _ws_new 10521 | нет | `NODES_SET {workspace}` + **`WORKSPACES <json>`** (создать, группа in/out); удаление/переименование/scope - шапка окна (settings-misc) |
| Удаление прокси полностью | _delete_everywhere 10773 | NODE_DELETE | - (в вебе: preview по OVERVIEW_STATE.protected/reserved) |
| Убрать из WorkSpace | _ws_remove_flow 10622 | нет | `NODES_SET {workspace:{id, member:false}}` (= remove_proxy) |
| Watcher вкл/выкл, цели, Авто-ротация, стоп вне пула | set_watcher_enabled 9130, toggle_watcher_target 9138, toggle_auto_rotation 9172, stop_outside_pool 9224 | нет | **новая `WATCHER <json>`** (хост держит `self.watcher_enabled/targets`; вопрос о стопе вне пула - вызов с confirm=False, ответ `outside`, затем `WATCHER {"stop_outside":true}`) |
| Выделение "IP обновлён сегодня" | _ip_updated_today 10046 | NODE_LIST.ip_at | - (считать в бэкенде) |
| ◎ Chrome | _open_chrome 7468 | нет | не нужен: бэкенд сам `chrome_launch.ensure_instance/launch(port)` (как веб цепочек) |
| ✈ ссылка Telegram | _copy_tg_proxy_link 11177 | нет | не нужен: бэкенд `telegram_proxy.build_tg_socks_url()` (читает порт из settings) |
| Копировать IP / служебные имена | 7144 / 7438 | NODE_LIST + OVERVIEW_STATE.links | клиент (clipboard) |
| Хост-IP топологии | _refresh_topology 8040 | нет | в `OVERVIEW_STATE.topology` (host_ip отдавать только по `reveal`) |
| Открыть мод Приложения/Цепочки (+FOCUS) | open_apps_mod 10333 / open_chains_mod 10365 | relay нет | в вебе - навигация в раздел Моды (?focus=); или бэкенд `mod_host.open_mod` + FOCUS (как Tk) |
| Действия карточек/секций модов | _mod_card_action 8525, _mod_section_action 8545 | нет | бэкенд шлёт `ACTION <json>` на control-порт мода напрямую (mod_host.send_control) - без IPC хоста; kind "host" - маршруты веба |
| ✎ Настроить | _jump_to_instance 11167 | (NODE_SHOW - Tk) | навигация веба на вкладку Прокси/узел |
| Подписка | open_subscription_dialog 12934 | - | группа proxies |

### 5.3 Новые команды хоста (предложение, все - JSON-ответ одной строкой, выполнение на Tk-потоке через `_ipc_on_gui`)
1. `OVERVIEW_STATE [<json opts>]` -> `{"ok":true, "nodes":[node_dict + {killswitch, dnd_pos, http_port, listen_host,
   stable_days, ar_member, no_egress, globe:"idle"|"checking"|"fail", chain_badge, reserve_badge, onbridge_refusal,
   lock_reason, tags:{label,label_color,badges:[{text,color}],links:[[l,v]],menu:[{mod,text}]}}], "topology":{stages:[[title,
   value,color]], note, host_ip_known}, "watcher":{enabled, targets, auto_rotation:{enabled,vless,awg}, pills:[{key,label,up,total,
   state}]}, "mods":[{id, live, saved_at, enabled, section}], "scope":"<ws id>"}`. Без url/ключей. `opts`: `{"host_ip":true}`
   - вернуть реальный IP хоста. Альтернатива: расширить NODE_LIST флагом - не рекомендуется (контракт модов).
2. `NODES_SET <json>` - `{"sids":[...], "set":{name?, order?, killswitch?, system_proxy?, telegram_proxy?, work_proxy?, bridge?,
   groups?:[ids], add_group?, remove_group?, clear_groups?, workspace?:{id, member}}}` -> `{"ok", "changed":[sid], "refused":
   [{sid, field, reason}], "added", "already"}`; refusal вместо messagebox (route lock SystemProxy).
3. `NODES_START <sid…|all|scope>` -> `{"ok", "queued", "reserved":[{sid,reason}]}`; `NODES_STOP <sid…|all>` -> `{"ok","stopped"}`.
4. `NODE_GLOBE <port>` -> `{"ok", "started":bool}` (false - уже идёт); итог через OVERVIEW_STATE.nodes[].globe / ip_confirmed.
5. `NODES_REORDER <json {"section":[sid…]}>` -> `{"ok"}` (выключает sort_default, учитывает running_first, как on_card_reorder).
6. `GROUPS <json>` - `{"op":"create","name"}` -> `{ok, group}` / `{"op":"rename","id","name"}` / `{"op":"delete","id",
   "mode":"only"|"with_proxies"}` -> `{ok, deleted_proxies:[sid], left:[sid]}`; ошибки `{"ok":false,"error":"taken"|"empty"|"no such group"}`.
7. `WORKSPACES <json>` - `{"op":"create","name?","add_sids?","add_group?"}`, `{"op":"group","ws","group","member"}`.
8. `WATCHER <json>` - `{enabled?}`, `{toggle_target:"all"|"group:<id>"}`, `{auto_rotation:bool}` -> `{ok, watcher, outside:n, pool}`,
   `{stop_outside:true}` -> `{ok, stopping:n}`.
9. (опц.) `OVERVIEW_VIEW <json>` - если решим, что вид общий с Tk (раздел 9): хост ставит view/filter/tabs и перестраивает чипы.
Все добавить в `COMMANDS_WITH_ARGS` (ipc_server.py:60), JSON-аргумент - в `REST_OF_LINE` (65), `OVERVIEW_STATE` - в QUIET_COMMANDS (67).

---

## 6. Предлагаемые эндпоинты API (префикс /api/main/overview)

Ошибки - `{detail}` как у цепочек: 404 нет узла/группы, 409 отказ хоста (текст причины), 422 плохой ввод, 503 хост не отвечает.

| Метод | Путь | Тело / query | Ответ / вызов |
|---|---|---|---|
| GET | /state | `?reveal_host_ip=0` | `{view:{mode, filter:{ref,by_type}, sort_default, running_first, sp_pin_top}, tabs:[{id,title,icon,system}], groups:[{id,name,count}], filter_options:[{section,ref,icon,name,count}], rows:[...], topology, watcher, selection_hint, counts:{total,running}, scope:{id,name}\|null, meta:{mode, host_up, sandbox}}`; `rows` готовые: `{kind:"topology"\|"header"\|"hint"\|"card"\|"mod_card", ...}` (бэкенд считает порядок через ordering/overview_filter/proxy_groups/apps_model - одна логика с Tk) |
| PUT | /view | `{mode?, filter_ref?, by_type?, sort_default?, running_first?}` | новое state |
| POST | /tabs | `{open:[gid]}` | открыть и сделать активной последнюю |
| DELETE | /tabs/{gid} | | закрыть |
| PUT | /tabs | `{order:[gid]}` | порядок |
| GET | /tab_picker | | `{system:[{id,title,icon,count,open}], types:[...], groups:[...]}` |
| GET/POST | /groups | `{name}` | список / GROUPS create (422 empty, 409 taken) |
| PATCH | /groups/{gid} | `{name}` | GROUPS rename |
| GET | /groups/{gid}/delete_preview | | `{members, exclusive:[{sid,name,port}], shared}` |
| DELETE | /groups/{gid} | `?mode=only\|with_proxies` | GROUPS delete |
| POST | /nodes/{sid}/toggle | | NODE_START/STOP (409 с причиной резерва) |
| POST | /nodes/start | `{sids?:[], all?:true}` | NODES_START -> `{queued, reserved}` |
| POST | /nodes/stop | `{sids?:[], all?:true}` | NODES_STOP; группа с SystemProxy - подтверждение на клиенте (`system:[names]` в rows header) |
| PATCH | /nodes/{sid} | `{name?, order?, killswitch?, system_proxy?, telegram_proxy?, work_proxy?, bridge?, groups?}` | NODES_SET (order: ≥0, число; 422) |
| POST | /nodes/groups | `{sids, group_id, member:true\|false}` / `{sids, clear:true}` | NODES_SET -> `{added, already}` |
| POST | /nodes/bridge | `{sids, on}` | NODES_SET bridge |
| POST | /nodes/onbridge | `{sids, on}` | NODE_SET_ON_BRIDGE по каждому -> `{changed, errors:[{sid,reason}]}` |
| GET/POST | /onbridge/migrate | | ONBRIDGE_MIGRATE --dry-run (план) / выполнить |
| POST | /nodes/check_ip | `{sids, bridge?:false}` | NODE_CHECK_IP по каждому -> `{checked, skipped}` |
| POST | /geo/refresh_all | | все прокси scope |
| POST | /nodes/{sid}/globe | | NODE_GLOBE -> `{started}`; итог SSE `globe` |
| POST | /nodes/{sid}/chrome | | chrome_launch в фоне -> `{started}`; SSE `chrome {sid, ok, error?}` |
| POST | /nodes/reorder | `{section:[sid]}` | NODES_REORDER |
| GET | /nodes/{sid}/menu | | состояние ПКМ: `{killswitch, onbridge:{on, disabled, why}, shows_bridge, classic_migrate_n, flags:{system,telegram,work,bridge}, groups:[{id,name,member}], workspaces:[{id,name,member}], apps:[{app_sys,title,position}], mod_items:[{mod,text,idx}], lock_reason}` |
| GET | /nodes/{sid}/names | | строки "…": `[{label,value}]` |
| POST | /nodes/{sid}/mod_menu/{idx} | | пункт меню мода (ACTION моду с [port,0,0]) |
| GET | /nodes/delete_preview | `?sids=` | `{locked:[{sid,name,reason}], last:bool, ws:{id,name}\|null}` |
| POST | /nodes/delete | `{sids, mode:"delete"\|"ws"}` | NODE_DELETE / NODES_SET workspace false |
| POST | /nodes/workspace | `{sids, ws_id, member}` | NODES_SET workspace |
| POST | /workspaces | `{add_sids?, add_group?}` | WORKSPACES create |
| POST | /groups/{gid}/workspace | `{ws_id, member}` | WORKSPACES group |
| GET | /select/updated_today | `?updated=true` | `{sids}` по ip_history last_ok_at (вид/scope) |
| GET | /watcher | | `{enabled, targets, auto_rotation, pills, menu:{all_total, groups:[{key,name,count}]}}` |
| POST | /watcher | `{enabled}` | WATCHER |
| POST | /watcher/targets | `{key}` | WATCHER toggle_target |
| POST | /watcher/auto_rotation | `{on}` | -> `{outside, pool, vless, awg}`; клиент спрашивает; |
| POST | /watcher/stop_outside | | WATCHER stop_outside |
| GET | /telegram_link | | `{url}` |
| POST | /mods/{mod_id}/action | `{card?, action, extra_text?, pointer?}` | ACTION моду / host-команда |
| POST | /mods/{mod_id}/section_action | `{action, keys}` | |
| POST | /mods/{mod_id}/start | | mod_host.open_mod |

SSE `/api/main/events` (общий поток основного окна), события раздела:
- `overview.nodes` `{changed:[{sid, ...поля карточки}], removed:[sid]}` - дифф по опросу OVERVIEW_STATE (~1 с);
- `overview.topology` `{stages, note}`; `overview.watcher` `{enabled, targets, auto_rotation, pills}`;
- `overview.mods` `{id, live, section}` - push/stale мода;
- `overview.changed` `{reason:"groups"|"tabs"|"view"|"workspaces"|"nodes_added"|"nodes_removed"}` - перезапросить /state;
- `overview.globe` `{sid, state:"checking"|"ok"|"fail"}`; `overview.chrome` `{sid, ok, error?}`;
- `host` `{up}` (общий). sandbox: те же события с `mock:true`.

---

## 7. React-компоненты и data-testid

`src/main/overview/`:
- `OverviewPage` (`ov-page`) - шапка + бары + список (виртуализация - 200+ карточек);
- `OverviewHeader` (`ov-start-all`, `ov-stop-all`, `ov-refresh-geo`, `ov-title`);
- `WatcherBar` (`ov-watcher-btn`, `ov-watcher-menu-btn`, `ov-pill-<key>`), `WatcherMenu` (`ov-watcher-menu`, `ov-wm-auto-rotation`,
  `ov-wm-target-all`, `ov-wm-target-group-<id>`), `StopOutsideDialog` (`ov-ar-stop-yes/no`);
- `ViewBar` (`ov-view-list`, `ov-view-groups`, `ov-sort-default`, `ov-filter-btn`, `ov-tab-<gid>`, `ov-tab-close-<gid>`, `ov-add-tab`),
  `FilterMenu` (`ov-filter-item-<ref>`, `ov-filter-by-type`, `ov-filter-running-first`), `TabPickerDialog` (`ov-picker-row-<gid>`, `ov-picker-open`);
- `ActionsBar` (`ov-groups-btn`, `ov-select-mode`, `ov-tg-link`, `ov-add-subscription`), `GroupsManagerDialog` (`ov-gm-new`, `ov-gm-rename-<id>`, `ov-gm-delete-<id>`);
- `SelectionBar` (`ov-sel-all`, `ov-sel-clear`, `ov-sel-filter`, `ov-sel-count`, `ov-sel-to-group`, `ov-sel-delete`, `ov-sel-mod-<mod>-<name>`), `BulkMenu`;
- `TopologyRow` (`ov-topology`, `ov-topo-stage-<i>`, `ov-topo-eye`);
- `SectionHeader` (`ov-sec-<key>`, `ov-sec-rename-<key>`, `ov-sec-start-<key>`, `ov-sec-stop-<key>`, `ov-sec-select-<key>`);
- `ProxyCard` (`ov-card-<sid>`; внутри `-check`, `-dot` (data-state=up|starting|unhealthy|down), `-order`, `-name`, `-rename`,
  `-badge-<kind>` (ks|work|tg|ar|chain|bridge|onbridge|reserve|group|mod-<i>), `-ports`, `-globe` (data-state), `-geo`, `-bridge`,
  `-toggle`, `-groups`, `-sid`, `-chrome`, `-view`);
- `ModSection` / `ModCard` (`ov-mod-<mod>-<key>`), `CardContextMenu` (`ov-ctx`, `ov-ctx-killswitch`, `ov-ctx-onbridge`, `ov-ctx-check-ip`,
  `ov-ctx-check-ip-bridge`, `ov-ctx-bridge-setup`, `ov-ctx-flag-<sys>`, `ov-ctx-group-<id>`, `ov-ctx-new-group`, `ov-ctx-ws-<id>`, `ov-ctx-delete`),
  `GroupContextMenu`, `CardGroupsMenu`, `ServiceNamesMenu`, `AppsMenu`, `WorkspaceSubmenu`;
- диалоги: `RenameProxyDialog`, `OrderDialog`, `DeleteProxiesDialog` (3 кнопки для WorkSpace), `DeleteGroupDialog`, `NewGroupDialog`, `MigrateOnBridgeDialog`.
Общие (shared): Menu/ContextMenu с чекбоксами и каскадами, Pill, SegmentedControl, TabChip с dnd (dnd-kit), InlineEdit, Toast/StatusLine, Confirm.
Мок: `src/main/mock/overview.ts` (узлы из sandbox, рантайм-мок).

---

## 8. Тест-сценарии e2e (sandbox) и опасное

Сценарии (`e2e/tests/ui.main.overview.spec.ts`, mock UI + api sandbox):
1. Рендер: "Списком" / "По группам" (секции, Unsorted, пустая группа - подсказка), топология с маской IP и глазом.
2. Фильтр по типу/группе/набору, "Сортировать по типу", "Включённые сверху"; сохранение после перезагрузки.
3. ⇅ вкл/выкл; drag карточки в секции -> порядок сохранён, ⇅ выключился; секция приложений не тянется.
4. Вкладки: открыть через пикер, переключить, перетащить, закрыть активную -> "По группам".
5. Карточка: старт -> ⏳ -> Стоп (мок 2 с), точка цветом; зарезервированный - 409 с причиной; переименование (✎ и двойной клик), # порядка (валидация <0 / не число).
6. Глобус: checking -> ok (green) / fail (red 2 с -> gray); клик по geo - копирование IP.
7. ПКМ: Killswitch, флаги категорий (появление на вкладке категории, pills), группы, новая группа, WorkSpace, Check IP (остановленный пропущен), удаление (подтверждение, защищённый - отказ, последний - отказ).
8. Выделение: режим, выделить все/группу, фильтр "IP обновлён сегодня", добавить в группу (added/already), Bridge/On-Bridge массово, удалить выбранные; в WorkSpace - 3 кнопки.
9. Группы: создать (занятое/пустое имя), переименовать inline (Enter ошибка - остаётся, blur - отмена), удалить "только раздел"/"с прокси" (эксклюзивные/общие).
10. Watcher: вкл/выкл, цели (All снимается при выборе группы), Авто-ротация -> вопрос стопа вне пула (да/нет), строки групп серые.
11. Секция мода: stale-подсказка и "▶ Запустить", кнопка карточки -> action (мок), выделение карточек мода и bulk-кнопка.
12. SSE: изменение статуса узла отражается без перезапроса; `overview.changed` -> перезапрос.

Опасно (только live, в тестах мокать):
- старт/стоп xray (NODE_START/STOP, start_all) - в sandbox только флаги в памяти;
- сеть: Check IP / geo (geo_ip.fetch_geo_via_socks, внешние сервисы), глобус (gstatic через SOCKS), IP хоста (`bridge.fetch_host_ip`) - мок-ответы;
- Chrome (`chrome_launch.launch` создаёт bat/ярлыки, запускает браузер) - мок `{ok, mock:true}`;
- запись instances.json / settings.json / ip_history.json / runtime/auto_rotation.json / бэкап переноса On-Bridge - только копии в PROTO_DATA_DIR;
- IPC 10199 и control-порты модов - не трогать; host_client в sandbox - фейковый объект; ACTION модам - мок;
- ONBRIDGE_MIGRATE без --dry-run, NODE_DELETE, "Остановить все" на живом хосте - только по явному действию пользователя;
- ссылка Telegram содержит локальный порт - не секрет, но не логировать URL узлов; NODE_CONF не проксировать (секреты).

---

## 9. Неясности и решения

1. **Общий или свой вид**: `overview_view_mode`, `overview_filter`, `running_first`, `overview_group_tabs` - писать в те же ключи
   (Tk и веб синхронны, но Tk не перестраивает чипы/кнопку фильтра по REFRESH - нужна `OVERVIEW_VIEW` или расширение
   `_refresh_views`) или держать веб-копию (`webui.overview` в settings.json / отдельный файл)? Предложение: свои ключи веба;
   `sort_default` - общий (контракт с Пультом профилей), запись + REFRESH (хост уже перекрашивает ⇅ в `_refresh_views`).
2. **Гонки записи settings.json**: `settings_manager.set_setting` - read-modify-write без межпроцессной блокировки; при одновременной
   записи хоста и веба одна правка может потеряться. Писать ли все settings-изменения Обзора через хост (IPC), как instances?
3. **Кто считает rows** - бэкенд (одна логика с Tk через overview_filter/ordering/proxy_groups) или клиент по сырым данным? Предложено бэкенд.
4. **Нагрузка OVERVIEW_STATE**: на Tk-потоке, ip_history.entry копирует запись на каждый узел; 200+ узлов каждую секунду - нужен
   дешёвый режим (`{"since": rev}` / только рантайм-поля) или частота 2 с.
5. **Стоп-подтверждения**: ■ группы спрашивает только при SystemProxy; "Остановить все" - без вопроса (хотя рвёт сессии Claude). Сохранить как в Tk или добавить вопрос в вебе?
6. **"Запустить все"** игнорирует WorkSpace, а "Обновить все гео" - учитывает. Повторить как есть?
7. **WorkSpace-селектор** (шапка окна, `open_workspace_menu` 10592, scope `workspace_current`) - группа settings-misc/main; Обзор
   только читает scope. Удалить/переименовать WorkSpace - там же. Согласовать владельца эндпоинтов `/api/main/workspaces`.
8. **Диалоги Bridge / OnBridge / Migrate / Подписка** - группа proxies; Обзор только открывает. Контракт открытия (роут/модалка) - в SPEC.
9. **Моды на Обзоре**: действия kind "mod" слать моду напрямую из бэкенда (минуя хост) - допустимо ли (хост логирует и запускает мод при
   необходимости, `_mod_deliver`)? Альтернатива - новая команда хоста `MOD_ACTION <mod> <json>`.
10. **Открытие модов Приложения/Цепочки с FOCUS** - в новом вебе это раздел SPA; Tk-окно мода не открывать? Решение - навигация внутри SPA.
11. **Глобус без новой команды**: можно пробовать generate_204 из бэкенда, но зелёный цвет и `_ip_confirmed_at` живут в хосте -
    будет расхождение Tk/веб. Нужна `NODE_GLOBE`.
12. **Цвет "ошибка"**: у карточки прокси нет отдельного состояния ошибки (red = остановлен); у карточек модов red = нет выхода. Нужен ли вебу
    `data-state=error` (no_egress, `_upstream_failures`)? OVERVIEW_STATE может отдать.
13. **Хост-IP**: показывать реальный IP только по явному "глазу" (не хранить, не логировать); отдавать с бэкенда только по запросу.
14. **Ссылки модов (`links`)** и бейджи с `edit` (напр. IP SystemProfile) - inline-правка в вебе: поддерживать `validate:"ip"`.
15. Мёртвый код: `_set_badge_label` 11412 (inline-правка бейджа прокси) не вызывается из `_card_model` - в веб не переносить; классическое
    "↪ On-Bridge" (`_set_on_bridge_many` 7636) убрано из меню - не переносить.
