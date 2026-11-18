"""Texts of mod "chains" (Цепочки): ru / en.

t(key, **kw): the mod's own strings in the app's language (settings.json "language", as mods/apps/apps_texts.py).
A key missing in the language falls back to en, then to the key itself.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

LANGS = ("ru", "en")

TEXTS: dict[str, dict[str, str]] = {
    "ru": {
        "title": "Цепочки - vless2socks",
        "head": "⛓ Цепочки",
        "go_main": "⌂ vless2socks",
        "new_chain": "+ Новая цепочка",
        "check_all": "⟳ Проверить все",
        "check_all_tip": "Проверить все запущенные цепочки сейчас",
        "empty": "Цепочек пока нет. Нажмите \"+ Новая цепочка\" и выберите первое звено (bridge1).",
        "owner": "для: {who}",
        "owner_more": " +{n}",
        "port": ":{port}",
        "port_tip": "Локальный порт цепочки: SOCKS5 :{port}, HTTP :{http}",
        "port_none": ":-",
        "port_none_tip": "Порт выдаётся при первом запуске",
        "start": "▶ Старт",
        "stop": "■ Стоп",
        "start_tip": "Запустить цепочку сейчас",
        "stop_tip": "Остановить цепочку - до \"Старт\" или перезапуска мода (даже с \"авто\")",
        "auto": "авто",
        "auto_tip": "Держать цепочку поднятой (Watcher)",
        "check": "⟳",
        "check_tip": "Проверить сейчас",
        "menu_auto": "🔄 Автоподбор…",
        "menu_auto_on": "🔄 Автоподбор (вкл)…",
        "pool_title": "Автоподбор: {role}",
        "pool_auto": "Автоподбор при падении: взять рабочий прокси пула с наименьшим пингом",
        "pool_chosen": "В пуле: {n}",
        "auto_saved_on": "Автоподбор включён, в пуле {n}",
        "auto_saved_off": "Автоподбор выключен",
        "auto_error": "Автоподбор: {error}",
        "chrome": "◎ Chrome",
        "chrome_tip": "Свой Chrome этой цепочки (профиль Chain{n}) через её порт; сначала проверка IP. "
                      "Остановленная цепочка запускается",
        "chrome_opening": "Chrome цепочки {name}: проверка IP…",
        "chrome_done": "Открыт {text}",
        "chrome_failed": "Chrome не открыт: {error}",
        "delete": "🗑",
        "delete_tip": "Удалить цепочку",
        "ask_delete": "Удалить цепочку \"{name}\"?",
        "ask_delete_users": "Удалить цепочку \"{name}\"?\n\nЕё используют приложения:\n{users}\n\n"
                            "Из их порядка резерва она пропадёт.",
        "service": "служебная · On-Bridge узла {name}",
        "system_tun": "Главный узел · TUN · :{port}",
        "system_tun_tip": "Главный узел: через него идёт системный TUN (весь трафик ПК и узлы vless2socks без своего "
                          "выхода). Bridge1 - автоподбор по умолчанию из набора \"Главный узел - прямые\" (узлы "
                          "VLESS, которые работают напрямую через физический адаптер: их находит проба, плюс "
                          "добавленные вручную); выбранный вами набор избранного сохраняется, и автоподбор ходит "
                          "по нему. Звенья можно добавлять как у обычной цепочки. Удалить нельзя - "
                          "только выключить в настройках (\"Главный узел + системный TUN\")",
        "direct_refresh": "⟳ прямые",
        "direct_tip": "Обновить набор \"Главный узел - прямые\": проверить, какие узлы VLESS работают напрямую.\n"
                      "В наборе: {n} (вручную: {manual}). Последняя проба: {when}, живых {alive} из {asked}.\n"
                      "Автоматически - раз в 30 минут и при смене сети. Узлы, добавленные вручную, не удаляются",
        "direct_asked": "Проба узлов напрямую запрошена - набор \"Главный узел - прямые\" обновится через несколько "
                        "секунд",
        "direct_failed": "Не удалось запросить пробу узлов напрямую",
        "system_tun_locked": "Главный узел нельзя удалить - выключите \"Главный узел + системный TUN\" в настройках",
        "main_fallback": "работает запасной набор прямых: {sid} - ни один узел выбранных наборов не отвечает, "
                         "они проверяются снова каждые 2 минуты",
        "tun_bypass": "↗ мимо TUN",
        "tun_bypass_tip": "Напрямую, мимо TUN: звенья цепочки и мосты bridge1 выходят напрямую через физический "
                          "адаптер (bin/xray-direct.exe), не через главный узел",
        "tun_bypass_off_tip": "Напрямую, мимо TUN (действует при включённом главном узле TUN): звенья цепочки и мосты "
                              "bridge1 выходят напрямую через физический адаптер, не через главный узел",
        "tun_bypass_on": "Цепочка {name}: напрямую, мимо TUN",
        "tun_bypass_off": "Цепочка {name}: через главный узел TUN",
        "service_tip": "Служебная цепочка On-Bridge: звено 2 - сам узел (свой сокет и ключ, выходной IP тот же), "
                       "bridge1 - мост из группы 🌉 Bridge с автоподбором по пингу. Нет живого моста - узел ждёт, "
                       "напрямую не ходит. Включается и настраивается в Обзоре vless2socks (ПКМ карточки узла)",
        "service_locked": "служебная цепочка On-Bridge: меняется из Обзора",
        "service_pool_saved": "Мосты служебной цепочки сохранены, в пуле {n}",
        "service_auto_always": "У служебной цепочки автоподбор моста всегда включён; в пуле {n}",
        "bridge_mode_group": "🌉 Мосты группы Bridge",
        "bridge_mode_sets": "⭐ Мосты из наборов избранного…",
        "bridge_add_sets": "＋ Добавить наборы…",
        "bridge_remove_set": "－ Убрать набор",
        "bridge_remove_set_item": "{name} · {n}",
        "bridge_remove_set_last": "{name} - последний набор: пул был бы пуст",
        "bridge_exclude": "🚫 Исключить мост",
        "bridge_exclude_last": "{name} - последний мост пула",
        "bridge_include": "↩ Вернуть мост",
        "bridge_drop_current": "🗑 Удалить текущий мост ({name})",
        "bridge_drop_last": "🗑 Удалить текущий мост - нельзя: это последний мост пула",
        "bridge_sets_only": "Наборы избранного: только при источнике \"наборы\"",
        "bridge_mode_group_tip": "Мост берётся из группы 🌉 Bridge (прокси с флагом Bridge): новый мост попадает "
                                 "в пул сам",
        "bridge_mode_sets_tip": "Мост берётся из объединения наборов избранного: любой тип прокси; сам узел, "
                                "прокси с On-Bridge и (для SystemProfile) мосты из России и Беларуси не берутся",
        "bridge_source_group": "Мост узла {name}: группа 🌉 Bridge, в пуле {n}",
        "bridge_source_sets": "Мост узла {name}: наборы {names}, в пуле {n}",
        "bridge_excluded": "Мост {bridge} исключён из пула ({n} в пуле)",
        "bridge_included": "Мост {bridge} снова в пуле ({n} в пуле)",
        "bridge_dropped": "Текущий мост {old} удалён из звена, теперь {new}",
        "bridge_error": "Мост служебной цепочки: {error}",
        "ask_delete_service": "Удалить служебную цепочку \"{name}\"?\n\nOn-Bridge узла {node} через цепочку "
                              "выключится: узел перестанет ехать через мост.",
        "menu_replace": "Заменить…",
        "menu_left": "← Влево",
        "menu_right": "Вправо →",
        "menu_remove": "Удалить звено",
        "menu_hop_id": "Служебный id звена: {id}",
        "menu_copy_id": "Копировать id звена",
        "id_copied": "Скопировано: {id}",
        "menu_type": "Тип звена: {type}",
        "type_pick_title": "Тип звена {role}: выберите прокси {type}",
        "type_changed": "Тип звена: {type}",
        "menu_lock": "🔒 Закрепить (без автоподбора)",
        "menu_unlock": "🔓 Открепить (автоподбор снова работает)",
        "lock_on": "Звено закреплено: автоподбор его не меняет",
        "lock_off": "Звено откреплено",
        "menu_set": "Избранное: {name}",
        "menu_set_none": "Избранное: нет",
        "set_own": "Без избранного (свой пул)",
        "set_new": "＋ Новое избранное {type}…",
        "set_edit": "✎ Изменить \"{name}\"…",
        "set_delete": "🗑 Удалить \"{name}\"…",
        "set_delete_ask": "Удалить избранное \"{name}\"? Звеньев с ним: {n} - у них останется последний пул.",
        "set_title_new": "Новое избранное {type}",
        "set_title_edit": "Избранное \"{name}\" ({type})",
        "set_name": "Имя избранного:",
        "set_all": "Отметить видимые",
        "set_none": "Снять видимые",
        "set_chosen": "В избранном: {n}",
        "set_bound": "Звено берёт автоподбор из избранного \"{name}\" ({n})",
        "set_unbound": "Звено без избранного: свой пул",
        "set_saved": "Избранное \"{name}\" сохранено: {n}",
        "set_deleted": "Избранное \"{name}\" удалено",
        "set_error": "Избранное: {error}",
        "set_reserve_hint": "Резервное звено: серые прокси резервировать нельзя (причина под строкой)",
        # favorites manager, fastest, reserve (decision of the user 09.11.2026)
        "menu_sets_manage": "★ Управление избранным…",
        "sets_btn": "★ Избранное",
        "sets_btn_tip": "Управление избранным: наборы прокси для автоподбора звеньев",
        "webui_btn": "🌐 Новый интерфейс",
        "webui_tip": "Открыть вкладку \"Цепочки\" в новом веб-интерфейсе (отдельное окно)",
        "webui_started": "Новый интерфейс открывается в отдельном окне…",
        "webui_no_python": "Новый интерфейс: не найден Python окружения ({path}). Соберите: python -m venv webui_proto/.venv и pip install -r requirements.txt",
        "webui_no_dist": "Новый интерфейс не собран ({path}). Соберите: cd webui_proto/frontend && npm ci && npm run build",
        "webui_failed": "Новый интерфейс не запустился: {err}",
        "sets_title": "Избранное - управление",
        "sets_hint": "Избранное - ваши наборы прокси: звено с избранным берёт автоподбор только из него. "
                     "Встроенные \"Все <тип>\" есть всегда.",
        "sets_empty": "Избранного пока нет. Нажмите \"＋ Новое избранное\".",
        "sets_row": "{types} · прокси: {n} · звеньев: {users}",
        "sets_new": "＋ Новое избранное",
        "sets_edit": "✎ Изменить",
        "sets_delete": "🗑 Удалить",
        "sets_close": "Закрыть",
        "menu_fast": "⚡ Самый быстрый (по пингу)",
        "fast_on": "Звено {n}: самый быстрый - Watcher держит рабочий прокси пула с наименьшим пингом",
        "fast_off": "Звено {n}: замена только при падении",
        "fast_locked": " (звено закреплено 🔒 - заработает после открепления)",
        "fast_error": "Самый быстрый: {error}",
        "menu_reserve": "🛡 Резерв (приватная копия WG/AmneziaWG)",
        "reserve_on": "Звено {n} в резерве: узлы его пула зарезервированы цепочкой, она держит свои приватные копии",
        "reserve_off": "Звено {n}: резерв снят, узлы можно запускать снова",
        "reserve_socket_off": " (🔌 через сокет выключено)",
        "reserve_error": "Резерв: {error}",
        "reserve_ask": "Включить резерв звена {n}?\n\nЭти запущенные узлы будут остановлены и не запустятся, "
                       "пока цепочка держит резерв:\n{nodes}",
        "reserve_types": "WireGuard + AmneziaWG",
        "socket_reserve_off": " (резерв снят)",
        "reserved_by": "зарезервирован цепочкой {name}",
        # a hop through the node's own socket, copies (decision of the user 09.11.2026)
        "menu_socket": "🔌 Через свой сокет узла",
        "socket_tip": "Через свой сокет узла: цепочка идёт в уже запущенный прокси vless2socks через его локальный "
                      "порт 127.0.0.1:<порт>, а не набирает этот сервер заново через предыдущее звено. Дальше трафик "
                      "идёт маршрутом самого узла (напрямую или через его служебную цепочку) и с его ключом - один "
                      "ключ WireGuard не работает в двух процессах сразу, так ничего не конкурирует. Автоподбор "
                      "такого звена может брать разные типы (WireGuard, AmneziaWG, OpenVPN и другие). Узел не "
                      "запущен - звено набирается через предыдущее, как обычно. Нельзя вместе с резервом.",
        "fast_tip": "Самый быстрый: цепочка постоянно замеряет пинг всех рабочих прокси пула или избранного звена "
                    "и держит самый быстрый. Переключается, если другой быстрее больше чем на 30 % и 100 мс, не "
                    "чаще раза в 5 минут; при отказе текущего - сразу.",
        "reserve_tip": "Резерв: только звенья 2..N с WireGuard / AmneziaWG. Все прокси пула резервируются цепочкой: "
                       "их узлы в vless2socks останавливаются и не запускаются, пока цепочка работает, а цепочка "
                       "поднимает свои приватные копии (WireGuard - внутри xray, AmneziaWG - отдельный mihomo на "
                       "своём порту). Так один ключ не используется двумя процессами. Нельзя вместе с "
                       "\"через сокет\".",
        "socket_on": "Звено {n} через свой сокет узла: узел остаётся на своём маршруте, автоподбор может брать "
                     "WireGuard, AmneziaWG и другие",
        "socket_off": "Звено {n} снова набирается через предыдущее звено",
        "socket_set_dropped": " (избранное отвязано: у звена через сокет свой пул разных типов)",
        "socket_error": "Через сокет: {error}",
        "menu_type_socket": "Тип звена: разные (через сокет)",
        "menu_set_socket": "Избранное: свой пул (разные типы через сокет)",
        "pool_socket_hint": "Звено через свой сокет узла: в пул можно брать прокси разных типов - WireGuard, "
                            "AmneziaWG (запущенные - через их сокет) и другие",
        "copy": "⧉ Копия",
        "copy_tip": "Создать копию - обычную цепочку с теми же звеньями. У копии служебной On-Bridge узел - звено "
                    "через свой сокет: его место можно автоподбирать",
        "capps_btn": "+ App.exe",
        "capps_btn_n": "+ App.exe · {n}",
        "capps_btn_tip": "Программы, которые идут через эту цепочку: список с путями, добавить .exe "
                         "(прикреплено: {n})",
        "capps_back": "Цепочки",
        "capps_sub": "⛓ {name}  ·  порт {port}  ·  программ: {n}",
        "capps_attached": "\"{app}\" теперь идёт через цепочку \"{name}\"",
        "capps_detached": "\"{app}\" больше не идёт через цепочку \"{name}\"",
        "capps_ask_detach": "Отвязать \"{app}\" от цепочки \"{name}\"?\n\nПрограмма останется в \"Приложениях\" "
                            "со своими остальными подгруппами.",
        "capps_file": "Выбрать .exe…",
        "capps_name": "Ввести имя программы…",
        "capps_name_prompt": "Имя программы (например Discord.exe):",
        "capps_error": "Приложения: {error}",
        "copied": "Создана копия {src}: {name}",
        "copy_error": "Копия: {error}",
        "last_hop": "Последнее звено цепочки удалить нельзя",
        "ask_remove_hop": "Удалить звено {role} ({title}) цепочки \"{name}\"?",
        "ask_remove_sole_bridge": "Удалить единственный мост {title} цепочки \"{name}\"?\n\n"
                                  "Цепочка останется из одного звена - выхода {exit}: он станет bridge1 и пойдёт "
                                  "через свой сокет (свой маршрут узла). Мост можно вернуть кнопкой ( + ) слева.",
        "sole_bridge_subs": "У цепочки есть сабцепочки: каждая единица - свой мост перед общим выходом. "
                            "Чтобы убрать мост, сначала удалите сабцепочки",
        "hop_removed": "Звено {title} удалено",
        "running": "работает",
        "stopped": "остановлена",
        "starting": "запускается…",
        "host_down": "vless2socks не отвечает - список прокси недоступен",
        "backoff": "Ошибка: {error} (повтор через {sec} с)",
        "no_via": "bridge1: нет запущенного прокси",
        "not_started": "цепочка не запущена",
        "backup_restored": "Восстановлен бэкап - данные перечитаны",
        "changed_outside": "settings.json изменён снаружи - данные перечитаны",
        "update_note": "Код мода обновлён. Работающие цепочки не трогаю: новый код применится при следующем "
                       "запуске мода или по кнопке (цепочки переподнимутся, разрыв на несколько секунд).",
        "update_btn": "Обновить сейчас",
        "update_ask": "Обновить мод \"Цепочки\" сейчас?\n\nВсе цепочки будут переподняты: соединения через них "
                      "прервутся на несколько секунд.",
        "update_started": "Обновляю мод - окно откроется заново",
        "update_failed": "Не удалось запустить обновление мода",
        "created": "Создана цепочка {name}",
        "err_title": "Цепочки",
        "tray_show": "Показать",
        "tray_show_tk": "Старый вид",
        "tray_check": "⟳ Проверить все",
        "tray_main": "⌂ Открыть vless2socks",
        "tray_quit": "Закрыть",
        "tray_title": "Цепочки (vless2socks)",
        # picker
        "pick_title_new": "Новая цепочка: первое звено (bridge1)",
        "pick_title_insert": "Новое звено: {role}",
        "pick_title_replace": "Замена звена: {role}",
        "pick_search": "Поиск по названию",
        "all_types": "Все типы",
        "all_ws": "Все WorkSpace",
        "all_groups": "Все группы",
        "pick_groups": "Группы приложений",
        "pick_proxies": "Прокси",
        "pick_ok": "Выбрать",
        "pick_cancel": "Отмена",
        "pick_none": "Нет подходящих прокси",
        "pick_unknown": "(нет в vless2socks)",
        "pick_chosen": "Выбрано: {name}",
        "pick_nothing": "Ничего не выбрано",
        "pick_host_down": "vless2socks не отвечает - список прокси пуст",
        # a hop: one proxy or several favorites sets (decision of the user 09.11.2026)
        "kind_title": "Новое звено: {role}",
        "kind_title_new": "Новая цепочка: первое звено (bridge1)",
        "kind_question": "Что поставить в звено?",
        "kind_proxy": "● Один прокси",
        "kind_proxy_sub": "Звено - один выбранный прокси; автоподбор (если включить) - по своему пулу",
        "kind_sets": "⭐ Наборы избранного",
        "kind_sets_sub": "Звено берёт прокси из одного или нескольких наборов избранного: автоподбор идёт по "
                         "всем их прокси",
        "sets_pick_title": "Наборы избранного: {role}",
        "sets_pick_hint": "Отметьте один или несколько наборов: автоподбор звена идёт по всем их прокси. Клик по "
                          "заголовку типа - отметить или снять всю группу. Серые наборы на это место не подходят "
                          "(причина под строкой)",
        "sets_pick_group_all": "Отметить все",
        "sets_pick_group_none": "Снять все",
        "sets_pick_count": "{n} прокси",
        "sets_pick_builtin": "встроенный",
        "sets_pick_chosen": "Выбрано: {n} наборов · {m} прокси",
        "sets_pick_empty": "Наборов нет - создайте \"＋ Новое избранное\"",
        "sets_pick_none_found": "Ничего не найдено",
        "menu_mode_proxy": "● Один прокси",
        "menu_mode_sets": "⭐ Наборы избранного…",
        "menu_sets_caption": "Наборы: {names} · {n}",
        "mode_proxy_tip": "Звено - один прокси: наборы избранного отвязываются, звено остаётся с текущим прокси, "
                          "автоподбор (если включён) - по своему пулу",
        "mode_sets_tip": "Режим наборов: на звено ставится один или несколько наборов избранного, автоподбор "
                         "берёт прокси из их объединения. Изменение набора сразу меняет все звенья с ним",
        "sets_bound": "Звено {n} берёт автоподбор из наборов: {names} ({m})",
        "sets_unbound": "Звено {n}: один прокси, автоподбор по своему пулу",
        "sets_no_ref": "В выбранных наборах нет прокси, который может стать этим звеном",
        "sets_reserve_ask": "Включить резерв?\n\nНа звене {n} прокси AmneziaWG работает только резервным звеном "
                            "(приватные копии цепочки). Узлы наборов будут зарезервированы цепочкой.\n\n{nodes}",
        "sets_reserve_stops": "Будут остановлены запущенные узлы:\n{nodes}",
        "sets_reserve_none": "Запущенных узлов для остановки нет.",
        # failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C)
        "sub_add": "＋ Сабцепочка",
        "sub_add_tip": "Добавить сабцепочку - копию цепочки со своим мостом на своих портах. При отказе "
                       "основной (2 пробы подряд) фронт цепочки сразу переключается на здоровую сабцепочку с "
                       "наименьшим пингом; порты клиентов и мост узла не меняются",
        "sub_add_no": "＋ Сабцепочка - нельзя: {why}",
        "sub_added": "Сабцепочка добавлена: мост {bridge}",
        "sub_removed": "Сабцепочка удалена",
        "sub_failed": "Сабцепочка: {error}",
        "ask_remove_sub": "Удалить сабцепочку {n} (мост {bridge}) цепочки \"{name}\"?",
        "units_head": "Единицы отказоустойчивости",
        "unit_main": "★ основная",
        "unit_sub": "сабцепочка {n}",
        "unit_ok": "● работает",
        "unit_kill": "⛔ killswitch - подбирает мост",
        "unit_wait": "… проверка",
        "unit_down": "✕ не отвечает",
        "unit_bridge": "мост: {name}",
        "unit_ping": "{ms} мс",
        "unit_active_tip": "Через эту единицу сейчас идут новые соединения",
        "unit_kill_tip": "Порт единицы закрыт (blackhole), фронт на неё не ведёт; killswitch снимется после рабочего "
                         "моста и прошедшей сквозной пробы",
        "unit_remove": "✕",
        "unit_remove_tip": "Удалить эту сабцепочку",
        "units_all_down": "Все единицы лежат: фронт цепочки в blackhole, узел ждёт",
        "subs_hint": "При сабцепочках звенья 2..N фиксированы: автоподбор, ⚡ fast и 🛡 резерв выключены. Сломается "
                     "звено 2..N - лягут все единицы, цепочка в killswitch до починки звена",
        "subs_off": "Не действует при сабцепочках: {hops}",
        "subs_off_hop": "звено {n} ({what})",
        "subs_off_auto": "авто",
        "subs_off_fast": "fast",
        "subs_off_reserve": "резерв",
        # sub-chains as mini strips, their hops editable (decision of the user 10.11.2026)
        "unit_strip_tip": "Сабцепочка {n}: звено 1 - свой мост этой единицы (щелчок - редактор звена 1 этой "
                          "сабцепочки), звенья 2..N - общие для всех единиц",
        "unit_hop_note": "звено 1 сабцепочки {n}",
        "shared_hop_note": "общее звено всех единиц",
        "unit_hop_error": "Звено 1 сабцепочки: {error}",
        "unit_hop_saved": "Звено 1 сабцепочки {n} сохранено",
        # the settings of the window (⚙)
        "settings_btn": "⚙",
        "settings_tip": "Настройки цепочек",
        "settings_title": "Настройки цепочек",
        "fo_sets_head": "Bridge отказоустойчивости",
        "fo_sets_now": "Наборы: {names}",
        "fo_sets_none": "Наборы: -",
        "fo_sets_choose": "Выбрать…",
        "fo_sets_hint": "Используются по умолчанию при создании сабцепочек и для Стандартной отказоустойчивости "
                        "цепочек SystemProfile; мосты из России и Беларуси не берутся",
        "fo_sets_title": "Bridge отказоустойчивости: наборы избранного",
        "fo_sets_saved": "Bridge отказоустойчивости: {names}",
        "fo_sets_error": "Bridge отказоустойчивости: {error}",
        "settings_close": "Закрыть",
        # copies of one WireGuard / AmneziaWG key (settings)
        "dd_head": "Копии AmneziaWG",
        "dd_hint": "Один ключ - одна сессия: прокси AmneziaWG / WireGuard с одним ключом выбивают друг друга, "
                   "цепочки на них падают. Остаётся по одному прокси на ключ, остальные удаляются из vless2socks",
        "dd_button": "Удалить копии AmneziaWG",
        "dd_none": "Копии AmneziaWG: копий нет",
        "dd_ask": "Прокси AmneziaWG / WireGuard с одним ключом: групп {groups}, к удалению {n}.\n\n{lines}\n\n"
                  "Ссылки цепочек, избранного и приложений перейдут на оставленные прокси. "
                  "Удалённые прокси пропадут из vless2socks - это нельзя отменить. Удалить?",
        "dd_line": "- оставить {keep}, удалить {n}: {names}",
        "dd_more": "… и ещё групп: {n}",
        "dd_names_more": " … ещё {n}",
        "dd_running": "Копии AmneziaWG: удаляю {n}…",
        "dd_done": "Копии AmneziaWG: удалено {n}",
        "dd_refused": "; отказано {n}: {items}",
        "dd_failed": "Копии AmneziaWG: не удалено: {error}",
        "dd_old_host": "Копии AmneziaWG: vless2socks не умеет удалять (старая версия или не отвечает); цепочки уже "
                       "переведены на оставленные прокси",
        # the standard failover (3 chains)
        "std_toggle": "Стандартная отказоустойчивость ({n} цепи)",
        "std_tip": "Включить: до {n} единиц - основная и сабцепочки с мостами из наборов \"Bridge "
                   "отказоустойчивости\" (⚙). Выключить: удалить все сабцепочки",
        "std_no": "Стандартная отказоустойчивость - нельзя: {why}",
        "std_on": "Стандартная отказоустойчивость включена: \"{name}\", сабцепочек {n}",
        "std_off": "Стандартная отказоустойчивость выключена: \"{name}\"",
        "std_failed": "Стандартная отказоустойчивость \"{name}\": {error}",
        "ask_std_off": "Удалить все сабцепочки цепочки \"{name}\"?",
        # the multiple choice in the head
        "select_mode": "Выбор",
        "select_mode_tip": "Выбрать несколько цепочек: галочки на карточках и действия над выбранными",
        "select_sp": "Выделить цепочки SystemProfile",
        "select_sp_tip": "Выделить цепочки, на которых сидят SystemProfile",
        "select_std": "Включить Стандарт. отказоустойчивость",
        "select_std_tip": "Включить Стандартную отказоустойчивость ({n} цепи) у каждой выбранной цепочки",
        "select_none": "Ничего не выбрано",
        "select_card_tip": "Выбрать цепочку",
        "select_sp_done": "Выделено цепочек SystemProfile: {n}",
        "select_std_done": "Стандартная отказоустойчивость включена: {ok} из {all}",
        "select_std_where": "где: {names}",
        "select_std_skip": "уже включена: {names}",
        "select_std_fail": "нет: {items}",
    },
    "en": {
        "title": "Chains - vless2socks",
        "head": "⛓ Chains",
        "go_main": "⌂ vless2socks",
        "new_chain": "+ New chain",
        "check_all": "⟳ Check all",
        "check_all_tip": "Check every running chain now",
        "empty": "No chains yet. Press \"+ New chain\" and choose the first hop (bridge1).",
        "owner": "for: {who}",
        "owner_more": " +{n}",
        "port": ":{port}",
        "port_tip": "Local port of the chain: SOCKS5 :{port}, HTTP :{http}",
        "port_none": ":-",
        "port_none_tip": "The port is given at the first start",
        "start": "▶ Start",
        "stop": "■ Stop",
        "start_tip": "Start the chain now",
        "stop_tip": "Stop the chain - until \"Start\" or a restart of the mod (even with \"auto\")",
        "auto": "auto",
        "auto_tip": "Keep the chain up (Watcher)",
        "check": "⟳",
        "check_tip": "Check now",
        "menu_auto": "🔄 Auto-pick…",
        "menu_auto_on": "🔄 Auto-pick (on)…",
        "pool_title": "Auto-pick: {role}",
        "pool_auto": "Auto-pick on failure: take the working pool proxy with the lowest ping",
        "pool_chosen": "In the pool: {n}",
        "auto_saved_on": "Auto-pick on, {n} in the pool",
        "auto_saved_off": "Auto-pick off",
        "auto_error": "Auto-pick: {error}",
        "chrome": "◎ Chrome",
        "chrome_tip": "This chain's own Chrome (profile Chain{n}) through its port; the IP is checked first. "
                      "A stopped chain is started",
        "chrome_opening": "Chrome of the chain {name}: checking the IP…",
        "chrome_done": "Opened {text}",
        "chrome_failed": "Chrome not opened: {error}",
        "delete": "🗑",
        "delete_tip": "Delete the chain",
        "ask_delete": "Delete the chain \"{name}\"?",
        "ask_delete_users": "Delete the chain \"{name}\"?\n\nApplications use it:\n{users}\n\n"
                            "It disappears from their fallback order.",
        "service": "service · On-Bridge of the node {name}",
        "system_tun": "Main node · TUN · :{port}",
        "system_tun_tip": "The main node: the system TUN goes through it (all PC traffic and the vless2socks nodes "
                          "without an exit of their own). Bridge1 is auto-picked by default from the set \"Главный "
                          "узел - прямые\" (the VLESS nodes that work directly through the physical adapter: found "
                          "by the probe, plus the ones added by hand); a favorites set you choose is kept and the "
                          "auto-pick walks it. Hops may be added as "
                          "in any chain. It cannot be deleted - only switched off in the settings",
        "direct_refresh": "⟳ direct",
        "direct_tip": "Refresh the set \"Главный узел - прямые\": check which VLESS nodes work directly.\n"
                      "In the set: {n} (by hand: {manual}). Last probe: {when}, alive {alive} of {asked}.\n"
                      "Automatically - every 30 minutes and when the network changes. Nodes added by hand stay",
        "direct_asked": "The direct probe is requested - the set will be updated in a few seconds",
        "direct_failed": "Could not request the direct probe",
        "tun_bypass": "↗ past TUN",
        "tun_bypass_tip": "Directly, past the TUN: the hops of the chain and the bridges of bridge1 go out directly "
                          "through the physical adapter (bin/xray-direct.exe), not through the main node",
        "tun_bypass_off_tip": "Directly, past the TUN (works while the main node TUN is on)",
        "tun_bypass_on": "Chain {name}: directly, past the TUN",
        "tun_bypass_off": "Chain {name}: through the main node TUN",
        "system_tun_locked": "The main node cannot be deleted - switch off \"Main node + system TUN\" in the settings",
        "main_fallback": "the fallback direct set works: {sid} - no node of the chosen sets answers, they are "
                         "checked again every 2 minutes",
        "service_tip": "The service On-Bridge chain: hop 2 is the node itself (its own socket and key, the same exit "
                       "IP), bridge1 - a bridge of the group 🌉 Bridge auto-picked by ping. No live bridge - the node "
                       "waits, never goes direct. Turned on and set up in the vless2socks Overview (right click on "
                       "the node card)",
        "service_locked": "service On-Bridge chain: changed from the Overview",
        "service_pool_saved": "Bridges of the service chain saved, {n} in the pool",
        "service_auto_always": "The bridge auto-pick of a service chain is always on; {n} in the pool",
        "bridge_mode_group": "🌉 Bridges of the group Bridge",
        "bridge_mode_sets": "⭐ Bridges from favorites sets…",
        "bridge_add_sets": "＋ Add sets…",
        "bridge_remove_set": "－ Remove a set",
        "bridge_remove_set_item": "{name} · {n}",
        "bridge_remove_set_last": "{name} - the last set: the pool would be empty",
        "bridge_exclude": "🚫 Exclude a bridge",
        "bridge_exclude_last": "{name} - the last bridge of the pool",
        "bridge_include": "↩ Take a bridge back",
        "bridge_drop_current": "🗑 Remove the current bridge ({name})",
        "bridge_drop_last": "🗑 Remove the current bridge - not possible: it is the last bridge of the pool",
        "bridge_sets_only": "Favorites sets: only with the source \"sets\"",
        "bridge_mode_group_tip": "The bridge is taken from the group 🌉 Bridge (proxies with the Bridge flag): a new "
                                 "bridge joins the pool by itself",
        "bridge_mode_sets_tip": "The bridge is taken from the union of favorites sets: any proxy type; the node "
                                "itself, On-Bridge proxies and (for SystemProfile) bridges in Russia / Belarus are "
                                "left out",
        "bridge_source_group": "Bridge of the node {name}: the group 🌉 Bridge, {n} in the pool",
        "bridge_source_sets": "Bridge of the node {name}: sets {names}, {n} in the pool",
        "bridge_excluded": "Bridge {bridge} left out of the pool ({n} in the pool)",
        "bridge_included": "Bridge {bridge} back in the pool ({n} in the pool)",
        "bridge_dropped": "The current bridge {old} removed from the hop, now {new}",
        "bridge_error": "Bridge of the service chain: {error}",
        "ask_delete_service": "Delete the service chain \"{name}\"?\n\nThe On-Bridge of the node {node} via the "
                              "chain is turned off: the node no longer rides the bridge.",
        "menu_replace": "Replace…",
        "menu_left": "← Left",
        "menu_right": "Right →",
        "menu_remove": "Remove the hop",
        "menu_hop_id": "Hop service id: {id}",
        "menu_copy_id": "Copy the hop id",
        "id_copied": "Copied: {id}",
        "menu_type": "Hop type: {type}",
        "type_pick_title": "Hop type {role}: choose a {type} proxy",
        "type_changed": "Hop type: {type}",
        "menu_lock": "🔒 Pin (no auto-pick)",
        "menu_unlock": "🔓 Unpin (auto-pick works again)",
        "lock_on": "The hop is pinned: auto-pick does not change it",
        "lock_off": "The hop is unpinned",
        "menu_set": "Favorites: {name}",
        "menu_set_none": "Favorites: none",
        "set_own": "No favorites (own pool)",
        "set_new": "＋ New {type} favorites…",
        "set_edit": "✎ Edit \"{name}\"…",
        "set_delete": "🗑 Delete \"{name}\"…",
        "set_delete_ask": "Delete the favorites \"{name}\"? Hops with it: {n} - they keep the last pool.",
        "set_title_new": "New {type} favorites",
        "set_title_edit": "Favorites \"{name}\" ({type})",
        "set_name": "Favorites name:",
        "set_all": "Check visible",
        "set_none": "Uncheck visible",
        "set_chosen": "In the favorites: {n}",
        "set_bound": "The hop auto-picks from the favorites \"{name}\" ({n})",
        "set_unbound": "The hop has no favorites: own pool",
        "set_saved": "Favorites \"{name}\" saved: {n}",
        "set_deleted": "Favorites \"{name}\" deleted",
        "set_error": "Favorites: {error}",
        "set_reserve_hint": "A reserved hop: gray proxies cannot be reserved (the reason is under the row)",
        "menu_sets_manage": "★ Manage favorites…",
        "sets_btn": "★ Favorites",
        "sets_btn_tip": "Manage favorites: proxy sets for the auto-pick of hops",
        "webui_btn": "🌐 New interface",
        "webui_tip": "Open the \"Chains\" tab in the new web interface (a separate window)",
        "webui_started": "The new interface opens in a separate window…",
        "webui_no_python": "New interface: the environment's Python was not found ({path}). Build: python -m venv webui_proto/.venv and pip install -r requirements.txt",
        "webui_no_dist": "The new interface is not built ({path}). Build: cd webui_proto/frontend && npm ci && npm run build",
        "webui_failed": "The new interface did not start: {err}",
        "sets_title": "Favorites - manage",
        "sets_hint": "Favorites are your proxy sets: a hop with favorites auto-picks only from them. "
                     "The built-in \"All <type>\" always exist.",
        "sets_empty": "No favorites yet. Press \"＋ New favorites\".",
        "sets_row": "{types} · proxies: {n} · hops: {users}",
        "sets_new": "＋ New favorites",
        "sets_edit": "✎ Edit",
        "sets_delete": "🗑 Delete",
        "sets_close": "Close",
        "menu_fast": "⚡ Fastest (by ping)",
        "fast_on": "Hop {n}: fastest - the Watcher keeps the working pool proxy with the lowest ping",
        "fast_off": "Hop {n}: replaced only on failure",
        "fast_locked": " (the hop is pinned 🔒 - works after unpinning)",
        "fast_error": "Fastest: {error}",
        "menu_reserve": "🛡 Reserve (private copy of WG/AmneziaWG)",
        "reserve_on": "Hop {n} reserved: the nodes of its pool are reserved by the chain, it runs private copies",
        "reserve_off": "Hop {n}: reserve released, the nodes may start again",
        "reserve_socket_off": " (🔌 via the socket turned off)",
        "reserve_error": "Reserve: {error}",
        "reserve_ask": "Turn on the reserve of hop {n}?\n\nThese running nodes are stopped and do not start while "
                       "the chain holds the reserve:\n{nodes}",
        "reserve_types": "WireGuard + AmneziaWG",
        "socket_reserve_off": " (reserve released)",
        "reserved_by": "reserved by the chain {name}",
        "menu_socket": "🔌 Via the node's own socket",
        "socket_tip": "Via the node's own socket: the chain goes into the running vless2socks proxy through its "
                      "local port 127.0.0.1:<port> instead of dialling that server again through the previous hop. "
                      "From there the traffic takes the node's own route (direct or its service chain) with its own "
                      "key - one WireGuard key does not work in two processes at once, so nothing races. Auto-pick "
                      "of such a hop may take mixed types (WireGuard, AmneziaWG, OpenVPN and others). A stopped "
                      "node is dialled through the previous hop as usual. Not together with the reserve.",
        "fast_tip": "Fastest: the chain keeps measuring the ping of every working proxy of the hop's pool or "
                    "favorites and holds the fastest one. It switches when another is faster by more than 30 % and "
                    "100 ms, at most once in 5 minutes; at once when the current one fails.",
        "reserve_tip": "Reserve: hops 2..N with WireGuard / AmneziaWG only. Every proxy of the pool is reserved by "
                       "the chain: its node in vless2socks is stopped and does not start while the chain runs, and "
                       "the chain runs its own private copies (WireGuard inside xray, AmneziaWG as its own mihomo "
                       "on its own port). So one key is never used by two processes. Not together with \"via the "
                       "socket\".",
        "socket_on": "Hop {n} via the node's own socket: the node keeps its own route, auto-pick may take "
                     "WireGuard, AmneziaWG and others",
        "socket_off": "Hop {n} is dialled through the previous hop again",
        "socket_set_dropped": " (the favorites are unbound: a hop via the socket has its own pool of mixed types)",
        "socket_error": "Via the socket: {error}",
        "menu_type_socket": "Hop type: mixed (via the socket)",
        "menu_set_socket": "Favorites: own pool (mixed types via the socket)",
        "pool_socket_hint": "A hop via the node's own socket: the pool may hold proxies of different types - "
                            "WireGuard, AmneziaWG (running ones - via their socket) and others",
        "copy": "⧉ Copy",
        "copy_tip": "Make a copy - an ordinary chain with the same hops. In a copy of a service On-Bridge chain the "
                    "node is a hop via its own socket: its place can be auto-picked",
        "capps_btn": "+ App.exe",
        "capps_btn_n": "+ App.exe · {n}",
        "capps_btn_tip": "The programs going through this chain: the list with paths, add an .exe (attached: {n})",
        "capps_back": "Chains",
        "capps_sub": "⛓ {name}  ·  port {port}  ·  programs: {n}",
        "capps_attached": "\"{app}\" now goes through the chain \"{name}\"",
        "capps_detached": "\"{app}\" no longer goes through the chain \"{name}\"",
        "capps_ask_detach": "Detach \"{app}\" from the chain \"{name}\"?\n\nThe program stays in \"Applications\" with its "
                            "other subgroups.",
        "capps_file": "Choose .exe…",
        "capps_name": "Type the program name…",
        "capps_name_prompt": "Program name (e.g. Discord.exe):",
        "capps_error": "Applications: {error}",
        "copied": "Copy of {src} made: {name}",
        "copy_error": "Copy: {error}",
        "last_hop": "The last hop of a chain cannot be removed",
        "ask_remove_hop": "Remove hop {role} ({title}) of the chain \"{name}\"?",
        "ask_remove_sole_bridge": "Remove the only bridge {title} of the chain \"{name}\"?\n\n"
                                  "The chain keeps one hop - the exit {exit}: it becomes bridge1 and goes through "
                                  "its own socket (the node's own route). Add a bridge back with ( + ) on the left.",
        "sole_bridge_subs": "The chain has sub-chains: each unit is its own bridge before the shared exit. "
                            "Remove the sub-chains first to drop the bridge",
        "hop_removed": "Hop {title} removed",
        "running": "running",
        "stopped": "stopped",
        "starting": "starting…",
        "host_down": "vless2socks does not answer - no proxy list",
        "backoff": "Error: {error} (retry in {sec} s)",
        "no_via": "bridge1: no running proxy",
        "not_started": "the chain is not running",
        "backup_restored": "A backup was restored - data re-read",
        "changed_outside": "settings.json changed outside - data re-read",
        "update_note": "The mod's code was updated. The working chains are kept: the new code is applied at the next "
                       "start of the mod or by the button (the chains come up again, a break of a few seconds).",
        "update_btn": "Update now",
        "update_ask": "Update the mod \"Chains\" now?\n\nEvery chain is brought up again: the connections through them "
                      "break for a few seconds.",
        "update_started": "Updating the mod - the window opens again",
        "update_failed": "Could not start the update of the mod",
        "created": "Chain {name} created",
        "err_title": "Chains",
        "tray_show": "Show",
        "tray_show_tk": "Old view",
        "tray_check": "⟳ Check all",
        "tray_main": "⌂ Open vless2socks",
        "tray_quit": "Close",
        "tray_title": "Chains (vless2socks)",
        "pick_title_new": "New chain: the first hop (bridge1)",
        "pick_title_insert": "New hop: {role}",
        "pick_title_replace": "Replace the hop: {role}",
        "pick_search": "Search by name",
        "all_types": "All types",
        "all_ws": "All WorkSpaces",
        "all_groups": "All groups",
        "pick_groups": "Application groups",
        "pick_proxies": "Proxies",
        "pick_ok": "Choose",
        "pick_cancel": "Cancel",
        "pick_none": "No matching proxies",
        "pick_unknown": "(not in vless2socks)",
        "pick_chosen": "Chosen: {name}",
        "pick_nothing": "Nothing chosen",
        "pick_host_down": "vless2socks does not answer - the proxy list is empty",
        "kind_title": "New hop: {role}",
        "kind_title_new": "New chain: the first hop (bridge1)",
        "kind_question": "What goes into the hop?",
        "kind_proxy": "● One proxy",
        "kind_proxy_sub": "The hop is one chosen proxy; the auto-pick (when on) uses its own pool",
        "kind_sets": "⭐ Favorites sets",
        "kind_sets_sub": "The hop takes proxies of one or several favorites sets: the auto-pick uses all their "
                         "proxies",
        "sets_pick_title": "Favorites sets: {role}",
        "sets_pick_hint": "Check one or several sets: the auto-pick of the hop uses all their proxies. A click on a "
                          "type header checks or unchecks the whole group. Gray sets do not fit this place (the "
                          "reason is under the row)",
        "sets_pick_group_all": "Check all",
        "sets_pick_group_none": "Uncheck all",
        "sets_pick_count": "{n} proxies",
        "sets_pick_builtin": "built-in",
        "sets_pick_chosen": "Chosen: {n} sets · {m} proxies",
        "sets_pick_empty": "No sets - create \"＋ New favorites\"",
        "sets_pick_none_found": "Nothing found",
        "menu_mode_proxy": "● One proxy",
        "menu_mode_sets": "⭐ Favorites sets…",
        "menu_sets_caption": "Sets: {names} · {n}",
        "mode_proxy_tip": "The hop is one proxy: the favorites sets are unbound, the hop keeps its current proxy, "
                          "the auto-pick (when on) uses its own pool",
        "mode_sets_tip": "Sets mode: one or several favorites sets are put on the hop, the auto-pick takes proxies "
                         "of their union. A change of a set changes every hop with it at once",
        "sets_bound": "Hop {n} auto-picks from the sets: {names} ({m})",
        "sets_unbound": "Hop {n}: one proxy, the auto-pick uses its own pool",
        "sets_no_ref": "The chosen sets have no proxy that can take this hop",
        "sets_reserve_ask": "Turn the reserve on?\n\nOn hop {n} an AmneziaWG proxy works only as a reserved hop "
                            "(private copies of the chain). The nodes of the sets will be reserved by the "
                            "chain.\n\n{nodes}",
        "sets_reserve_stops": "Running nodes to be stopped:\n{nodes}",
        "sets_reserve_none": "No running nodes to stop.",
        # failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C)
        "sub_add": "＋ Sub-chain",
        "sub_add_tip": "Add a sub-chain - a copy of the chain with its own bridge on its own ports. When "
                       "the main one fails (2 probes in a row) the front of the chain switches at once to the healthy "
                       "sub-chain with the lowest ping; the client ports and the node's bridge stay",
        "sub_add_no": "＋ Sub-chain - not possible: {why}",
        "sub_added": "Sub-chain added: bridge {bridge}",
        "sub_removed": "Sub-chain removed",
        "sub_failed": "Sub-chain: {error}",
        "ask_remove_sub": "Remove sub-chain {n} (bridge {bridge}) of the chain \"{name}\"?",
        "units_head": "Failover units",
        "unit_main": "★ main",
        "unit_sub": "sub-chain {n}",
        "unit_ok": "● works",
        "unit_kill": "⛔ killswitch - picking a bridge",
        "unit_wait": "… checking",
        "unit_down": "✕ does not answer",
        "unit_bridge": "bridge: {name}",
        "unit_ping": "{ms} ms",
        "unit_active_tip": "New connections go through this unit now",
        "unit_kill_tip": "The unit's port is closed (blackhole), the front does not route to it; the killswitch goes "
                         "off after a working bridge and a passed end-to-end probe",
        "unit_remove": "✕",
        "unit_remove_tip": "Remove this sub-chain",
        "units_all_down": "All units are down: the front of the chain goes to blackhole, the node waits",
        "subs_hint": "With sub-chains hops 2..N are fixed: auto-pick, ⚡ fast and 🛡 reserve are off. A broken hop "
                     "2..N takes down all units - the chain stays in killswitch until the hop is fixed",
        "subs_off": "Does not act with sub-chains: {hops}",
        "subs_off_hop": "hop {n} ({what})",
        "subs_off_auto": "auto",
        "subs_off_fast": "fast",
        "subs_off_reserve": "reserve",
        # sub-chains as mini strips, their hops editable (decision of the user 10.11.2026)
        "unit_strip_tip": "Sub-chain {n}: hop 1 - the own bridge of this unit (click - the editor of hop 1 of this "
                          "sub-chain), hops 2..N - shared by all units",
        "unit_hop_note": "hop 1 of sub-chain {n}",
        "shared_hop_note": "a hop shared by all units",
        "unit_hop_error": "Hop 1 of the sub-chain: {error}",
        "unit_hop_saved": "Hop 1 of sub-chain {n} saved",
        # the settings of the window (⚙)
        "settings_btn": "⚙",
        "settings_tip": "Chains settings",
        "settings_title": "Chains settings",
        "fo_sets_head": "Failover bridge",
        "fo_sets_now": "Sets: {names}",
        "fo_sets_none": "Sets: -",
        "fo_sets_choose": "Choose…",
        "fo_sets_hint": "Used by default when sub-chains are created and for the Standard failover of the "
                        "SystemProfile chains; bridges in Russia and Belarus are not taken",
        "fo_sets_title": "Failover bridge: favorites sets",
        "fo_sets_saved": "Failover bridge: {names}",
        "fo_sets_error": "Failover bridge: {error}",
        "settings_close": "Close",
        # copies of one WireGuard / AmneziaWG key (settings)
        "dd_head": "AmneziaWG copies",
        "dd_hint": "One key - one session: AmneziaWG / WireGuard proxies with one key knock each other off, the "
                   "chains on them fail. One proxy per key stays, the rest are deleted from vless2socks",
        "dd_button": "Delete AmneziaWG copies",
        "dd_none": "AmneziaWG copies: none",
        "dd_ask": "AmneziaWG / WireGuard proxies with one key: groups {groups}, to delete {n}.\n\n{lines}\n\n"
                  "The links of chains, favorites and applications move to the kept proxies. "
                  "The deleted proxies leave vless2socks - this cannot be undone. Delete?",
        "dd_line": "- keep {keep}, delete {n}: {names}",
        "dd_more": "… and more groups: {n}",
        "dd_names_more": " … {n} more",
        "dd_running": "AmneziaWG copies: deleting {n}…",
        "dd_done": "AmneziaWG copies: deleted {n}",
        "dd_refused": "; refused {n}: {items}",
        "dd_failed": "AmneziaWG copies: not deleted: {error}",
        "dd_old_host": "AmneziaWG copies: vless2socks cannot delete (an old version or not answering); the chains "
                       "already use the kept proxies",
        # the standard failover (3 chains)
        "std_toggle": "Standard failover ({n} chains)",
        "std_tip": "On: up to {n} units - the main one and sub-chains with bridges of the \"Failover bridge\" sets "
                   "(⚙). Off: remove all sub-chains",
        "std_no": "Standard failover - not possible: {why}",
        "std_on": "Standard failover on: \"{name}\", sub-chains {n}",
        "std_off": "Standard failover off: \"{name}\"",
        "std_failed": "Standard failover \"{name}\": {error}",
        "ask_std_off": "Remove all sub-chains of the chain \"{name}\"?",
        # the multiple choice in the head
        "select_mode": "Select",
        "select_mode_tip": "Select several chains: checks on the cards and actions on the selected ones",
        "select_sp": "Select SystemProfile chains",
        "select_sp_tip": "Select the chains the SystemProfiles ride",
        "select_std": "Turn on Standard failover",
        "select_std_tip": "Turn on the Standard failover ({n} chains) of every selected chain",
        "select_none": "Nothing selected",
        "select_card_tip": "Select the chain",
        "select_sp_done": "SystemProfile chains selected: {n}",
        "select_std_done": "Standard failover on: {ok} of {all}",
        "select_std_where": "where: {names}",
        "select_std_skip": "already on: {names}",
        "select_std_fail": "not: {items}",
    },
}


def settings_language(get: Optional[Callable[..., Any]] = None) -> str:
    """The app's language (settings.json "language"); en when unknown."""
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    try:
        lang = get("language", "en")
    except Exception:
        lang = "en"
    return lang if lang in LANGS else "en"


def tr(key: str, lang: str, **kwargs: Any) -> str:
    lang = lang if lang in LANGS else "en"
    val = TEXTS.get(lang, {}).get(key)
    if val is None:
        val = TEXTS["en"].get(key, key)
    if kwargs:
        try:
            return val.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return val
    return val


def t(key: str, **kwargs: Any) -> str:
    """tr() in the app's language now."""
    return tr(key, settings_language(), **kwargs)
