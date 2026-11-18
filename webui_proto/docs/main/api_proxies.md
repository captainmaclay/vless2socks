## Прокси
(агент proxies, фаза C, 14.11.2026; требования - req_proxies.md, решения - SPEC.md 2.4)

Вкладка: вместо страниц по 10 Tk-вкладок - список-сайдбар с поиском (имя, sid, порт, страна, протокол, #номер) и
панель выбранного узла (`#/proxies/<sid>`). Панель: статус + Старт/Стоп + удаление, имя/номер (инлайн), гео/глобус/IP
(клик = копировать) + история + "Проверить IP и гео", Host/Port (строгая проверка, своя кнопка "Сохранить",
защищённый узел - поля закрыты), "Освободить порт" (подтверждение, danger), Killswitch + бейдж + проверка, флаги
System/Work/Telegram/Bridge, ⛓ On-Bridge через цепочку (+ OnBridgeDialog по метке), меню групп, протокол (5 радио,
vmess/trojan/ss - "не поддерживается"), VLESS-поле (SecretField) или сводка + редактор, "Сохранить и перезапустить", лог.
Классического Bridge-диалога нет: только перенос On-Bridge на цепочки (кнопка в сайдбаре / на узле) и OnBridgeDialog.

Секреты: ни один ответ, кроме `GET /proxies/{sid}/secret` и `POST /proxies/{sid}/export_conf` (оба danger, `no-store`),
не содержит ссылок, ключей, паролей, uuid; лог и тексты ошибок проходят `host_web.proxies.scrub`. Формы редакторов
приходят с масками (`has_password`, `has_private_key`, `has_psk`, `has_profile`); пустое секретное поле = `null` =
"оставить как есть". SecretField: маска, 👁 = явный запрос `/secret` (через 30 с прячется, нетронутое значение
убирается со страницы), 📋 копирует без показа. Пакет .conf и подписка: ссылки держит хост под token, в окно не уходят.
Черновики (ссылка, host/port) живут на странице до "Сохранить" (req 9.14).

Маршруты-действия (для кнопок оболочки): `#/proxies/_add` (пустой узел), `_add_socks5` / `_add_wireguard` /
`_add_amneziawg` / `_add_openvpn` (редактор; узел создаётся только на первом OK), `_batch`, `_sub`, `_migrate`.

### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ (op) |
|---|---|---|---|
| GET | /proxies | | `{items:[ROW], workspace:{id,name}\|null, classic_onbridge:n}` (`proxies.list`) |
| GET | /proxies/meta | | `{start_port, schemes, unsupported}` |
| GET / POST | /proxies/groups | `{name, sid?}` | `{groups:[{id,name}]}` / `{group, node?}`; 409 `taken`, 422 пустое имя |
| POST | /proxies | `{name?}` | `{node:NODE}` - первый свободный порт от `proxy_start_port`, order max+1, "Proxy N", показанный WorkSpace, Chrome-экземпляр |
| GET | /proxies/{sid} | | `{node:NODE}` |
| PATCH | /proxies/{sid} | `{name?, order?, host?, port?, killswitch?, system_proxy?, work_proxy?, telegram_proxy?, bridge?, groups?, tun_bypass?}` (tun_bypass - "Напрямую, мимо TUN", instances.json, 16.11.2026) | `{node}`; order "1,5"->1.5, <0 / не число -> 422 bad_args; host без пробелов, порт 1..55535 (HTTP = +10000), занят другим узлом -> 409 `port_taken`; защищённый узел: host/port, снятие System_Proxy -> 409 `locked` |
| POST | /proxies/{sid}/toggle | | `{node, action:"start"\|"stop"}`; 409 `no_url` "Введите ссылку VLESS", `bad_args` (чужая схема, vmess/trojan/ss "не поддерживается"), `reserved`, `busy` |
| POST | /proxies/{sid}/apply | `{url?, host?, port?, killswitch?, confirm_pinned?}` | `{node, action:"start"\|"restart"}`; url VLESS-поля: текст WG/AWG .conf или wg://, awg:// -> своя ссылка; защищённый узел + новая ссылка -> 409 `pinned` (UI спрашивает и повторяет с `confirm_pinned:true`) |
| GET | /proxies/{sid}/upstream | | `{form:{proto, has_url, valid, fields}}` - маски секретов |
| PUT | /proxies/{sid}/upstream | `{proto:"vless", url}` \| `{proto:"socks5", link}` \| `{proto:"socks5", fields:{name,address,port,username,password\|null}}` \| `{proto:"wireguard"\|"amneziawg", fields:{private_key\|null, psk\|null, public_key, address, port, local_address, allowed_ips, dns, mtu, keepalive, awg_text, name}}`, `confirm_pinned?` | `{node, needs_restart}`; 422 bad_args (адрес, порт 1-65535, ключи, плохая ссылка) / 409 pinned |
| PUT | /proxies/{sid}/openvpn | `{ovpn_text, attachments:{ca\|cert\|key\|pkcs12\|tls-auth\|tls-crypt\|tls-crypt-v2: {name,b64}}, key_direction, username, password\|null, key_password\|null, name, via}` | `{node, needs_restart}`; пустой текст = собранный профиль; 413 > 150 КБ |
| POST | /proxies/parse_conf | `{text, kind}` | `{kind, switched_to_awg, fields}` (с ключами - ввод самого пользователя в его форму) |
| POST | /proxies/{sid}/export_conf | `{fields, kind}` | `{text}` - .conf с ключами (danger, явное действие "Сохранить как .conf") |
| GET | /proxies/{sid}/secret | | `{sid, proto, url}` (danger) - 👁 / 📋 |
| POST | /proxies/{sid}/free_port | | `{ok_kill, message, node}` (danger; UI спрашивает) |
| POST | /proxies/{sid}/verify_killswitch | | `{started, node}`; остановлен -> 409 `stopped`; итог - `node.ks_check {state:"running"\|"ok"\|"fail"\|"info", text}` |
| POST | /proxies/{sid}/check_geo | `{with_bridge?}` | `{started, node}` (started=false - остановлен) |
| POST | /proxies/{sid}/globe | | `{started, node}`; 409 `busy`; итог `node.globe` idle/checking/fail (fail ~2 с), зелёный = `node.ip.confirmed` |
| GET | /proxies/{sid}/ip_history | | `{head, days, rows:[{kind:"ip"\|"bridge"\|"event", from, to, n, result, ip, info}]}` |
| GET | /proxies/{sid}/log?after= | | `{seq, lines}` (хвост 500, scrub) + узел наблюдается 30 с |
| POST | /proxies/{sid}/watch | | `{ok}` - продлить наблюдение (SSE лог/проверки), фронт шлёт раз в 20 с |
| POST | /proxies/delete_check | `{sids}` | `{workspace\|null, locked:[{sid,name,reason}], last, names:[{sid,name,port}]}` - превью строгого удаления |
| POST | /proxies/ws_remove | `{sids}` | `{removed, workspace}` - "Убрать из WorkSpace" (прокси остаются); 422 bad_args нет WorkSpace |
| POST | /nodes/delete | `{sids}` | `{deleted, refused}` (общий NODE_DELETE: защищённые/резерв/последний - отказ); фронт шлёт только незащищённые из превью |
| POST / GET | /proxies/{sid}/onbridge | `{on}` | `{node}` / вид OnBridgeDialog `{chain, source, sets, bridges:[{sid,name,port,state,ip,in_pool,now}], pref, now, now_text, node}`; OpenVPN / мост -> 409 |
| PUT | /proxies/{sid}/onbridge/pool | `{pref, exclude}` | вид; пул пуст / снятый "первым" -> 422 |
| POST | /proxies/{sid}/onbridge/source | `{source:"group"\|"sets", set_ids}` | вид |
| POST | /proxies/{sid}/onbridge/drop | | вид; последний мост пула -> 409 |
| GET / POST | /proxies/onbridge_migrate | | план `{plan:[{sid,name,port,proto,action:"chain"\|"skip",why,...}]}` / перенос (danger) `{plan, backup, done, skip, errors}` |
| POST | /conf_batch/read | `{text?, files?:[{name,b64}]}` (.conf/.zip, до 10 МБ) | `{token, rows:[{i,name,kind,type_title,badge,endpoint,error,duplicate,checked}]}` - бэкенд разбирает conf_batch, ссылки - хосту |
| POST | /conf_batch/add | `{token, items:[{i,name}]}` | `{created:[{sid,name,port}]}`; token одноразовый, устарел -> 404 |
| POST | /subscriptions/preview | `{url}` \| `{url?, text}` | `{token, count, duplicates, unsupported, invalid, route, url_host}`; live: загрузка в бэкенде (напрямую, затем через HTTP-порты работающих, System Proxy первым); 409 `sub_bad_url` / `sub_network` / `sub_http_status` / `sub_bad_format` / `sub_too_large` |
| POST | /subscriptions | `{token, group_id? \| new_group?, start_after}` | `{ports, group_id, group_name, subscription, created:[sid]}`; 409 `sub_no_links`, `sub_no_ports` |
| GET | /subscriptions | | `{subscriptions:[{id, url_host (без пути/токена), type, group, last_added, updated}]}` |
| GET | /openvpn/status | | `{installed, exe, install:{state,text}}` |
| POST | /openvpn/install | | `{started}` (danger, winget; песочница -> 409 `sandbox`) |

ROW = `{sid, name, order, port, flag, country, proto, has_url, state, running, healthy, transitioning, system_proxy,
work_proxy, telegram_proxy, bridge, onbridge, reserved:bool, groups, killswitch, tun_bypass}`.
NODE = ROW + `{host, listen, http_port, order_text, geo_text, verified, upstream_summary (без отката на ссылку),
on_bridge_classic, onbridge_chain:{id,name,text}|null, onbridge_refusal, chain_bridge:{chain,port,text}|null,
reserved:{chain,name}|null, reserve_reason, route_lock, tag_label:{text,color}, subscription,
ip:{ip,flag,country,summary,confirmed,stable_days,at}, globe, ks_check|null, log_seq}`.
state: stopped / starting / running / stopping / error / reserved.

### Операции хоста WEB (host_web/proxies.py, proxies_extra.py)
`proxies.list, get, checks, log, ip_history, secret*, update, apply, toggle, add, delete_check, ws_remove, free_port*,
verify_killswitch, check_geo, globe, groups, group_create, meta, upstream_form, set_upstream, parse_conf (tk=False),
export_conf*, set_openvpn`, `openvpn.status, openvpn.install*`, `conf_batch.read, add`, `subscriptions.preview, add,
list`, `onbridge.set, get, save_pool, source, drop, migrate_plan, migrate*` (* - danger, нужен token). Аргументы и
ответы - как в таблице выше (бэкенд только переименовывает пути). Отказы - `WebError(текст, code)`, код приходит во
фронт как `ApiError.code`.

### SSE (/api/main/events)
- `nodes.states` / `nodes.changed` (общие) - список перечитывается, панель узла - если изменился он;
- `proxies.check {sid, state, globe, ks, geo, ip, seq, flag}` - для наблюдаемых узлов (открытая панель), панель перечитывается;
- `proxies.log {sid, seq, lines, reset}` - новые строки лога наблюдаемых узлов (опрос раз в 1 с, хвост 500).

### Песочница (main_ui/sandbox/proxies.py)
Фиктивные upstream в "_"-ключах демо-узлов (RFC 5737 адреса, выдуманные ключи): Proxy-1 - защищён профилем
(route_lock, тег), Proxy-3 - мост, Proxy-7 - OpenVPN, Proxy-8 - классический On-Bridge. Подписка "скачивается" из
URL (`.../fail` - сеть, `.../format` - формат, `.../empty` - нет vless). Показанный WorkSpace - выбор шапки
(state.app.workspace, "Убрать из WorkSpace" ставит `workspaces_excluded`). Ответы с `mock:true`.

### Тесты
- e2e `e2e/tests/main.proxies.spec.ts` (19, песочница, serial; скриншоты в %TEMP%\v2s_shots_proxies с проверкой, что
  на странице нет секретов фикстур); `node run.mjs --project main --grep "proxies:"`.
- unittest `tests/test_host_web_proxies.py` (18, на `tests.gui_base._Base`: без процессов, сети, IPC, Chrome-файлов).
