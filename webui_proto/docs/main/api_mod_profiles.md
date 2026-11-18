# Моды -> Профиль (#/mods/profiles) - веб-раздел Пульта профилей
(агент mod_profiles, 14.11.2026; источник - mods/profiles/profiles_console.py + dialogs.py)

Данные и действия - у мода (он владелец system_profiles.json и запускает наборы): live - `WEB <json>` в порт
управления мода 127.0.0.1:10198 (`V2S_MOD_PORT_PROFILES`) -> `mods/profiles/web_api.py`; sandbox -
`main_ui/sandbox/mod_profiles.py` (не @sb_op: это операции мода, а не хоста; parity host_web<->sandbox не меняется;
состояние в `SandboxHost.state["mod_profiles"]`, сбрасывается `/sandbox/reset`). Без SSE: раздел опрашивает
`GET /state` раз в 3 с, пока открыт. Ошибки: мод не запущен -> 503 `mod_down`; мод со старым кодом (UNKNOWN на WEB)
-> 501 `mod_old`; bad_args 422, not_found 404, остальное 409 `{detail, code}` (running, no_profile, not_pinned,
already_pinned, node_taken, no_shortcut, refused ...).

| Метод | Путь (/api/main) | Тело / query | op мода | Ответ |
|---|---|---|---|---|
| GET | /mod/profiles/state | | state | `{rows:[ROW], live, error, sort_default, buttons:[wslcli,cli,gui], desktop_shortcuts, retired:[{id,state,n}], jobs}` |
| GET | /mod/profiles/candidates | | candidates | `{nodes:[{sid,name,port,running,ip,country,target}], hint}` - свободные System_Proxy, работающие первыми |
| GET | /mod/profiles/{id}/names | | service_names | `{lines:[{label,value}], hint}` |
| GET | /mod/profiles/{id}/repin | `port?, now?` | repin | `{title, current, email, manual_ip, target, prompt, placeholder, install_head, install_prompt, install_text, warning, now}` |
| GET | /mod/profiles/{id}/unpin_check | | unpin_check | `{running:[...], port, text}` |
| POST | /mod/profiles/{id}/unpin | | unpin (с проверкой набора) | `{old_port}`; 409 running |
| POST | /mod/profiles/{id}/pin | `{port}` | pin | `{profile}` |
| POST | /mod/profiles/create | `{port?}` | create (+pin) | `{profile:{id,logical,port}}` |
| PATCH | /mod/profiles/{id} | одно из `name / logical / email / manual_ip / agy` | rename / logical / email / manual_ip / agy | |
| PUT | /mod/profiles/order | `{ids}` | order (+ sort_default off, REFRESH хоста) | `{ids, sort_default}` |
| PUT | /mod/profiles/view | `{sort_default?, buttons?, desktop_shortcuts?}` | sort_default / buttons / desktop_shortcuts | |
| POST | /mod/profiles/{id}/check_ip | `{bridge?}` | check_ip (NODE_CHECK_IP хоста) | `{port}` |
| POST | /mod/profiles/on_bridge | `{sid, on}` | on_bridge (NODE_SET_ON_BRIDGE) | |
| POST | /mod/profiles/{id}/launch | `{kind: cli\|gui\|wslcli\|chrome\|agy}` | launch | `{started}` (песочница только записывает) |
| POST | /mod/profiles/delete_prompt | `{ids}` | delete_prompt | `{ids, head, prompt}` |
| GET / POST | /mod/profiles/tails, /tails/recheck | | tails / tails_recheck | `{lines, none, log, log_path, prompt}` / `{ids}` |
| POST | /mod/profiles/wsl_gui/confirm, /wsl_gui/update | `{ids}` | wsl_gui_confirm / wsl_gui_update | `{ok_to_run, text}` / `{job}` |
| POST | /mod/profiles/wsl_restart | | wsl_restart | `{job}` |
| GET | /mod/profiles/jobs/{jid} | | job | `{job:{id,kind,title,done,ok,result,lines}}` |
| GET | /mod/profiles/_sandbox | | - | только песочница: `{launched}`; live 409 |

**Отдельное окно пульта** (15.11.2026): `POST /api/main/mods/profiles/window` (без тела) -> op хоста `mods.window
{id:"profiles"}` (host_web/mods.py -> `app.open_mod_window`: `app_window --app profiles --mode live`, frozen
`<exe> --webui profiles`, + мод в фоне) -> `{started, id}`; песочница - `{started:true, mock:true, id}`, ничего не
открывает. Окно одно (мьютекс на app): повторный вызов поднимает открытое. Ошибки: 404 not_found, 409 disabled /
unsupported. Страница окна - `/profiles` (SPA fallback server.py, standalone ProfilesSection), API тот же
`/api/main/mod/profiles/*`. Тесты: tests/test_host_web_mods.py (WindowTest), backend/test_parity.py.

ROW = `{id, logical, sid, user_name, name, email, email_detected, email_manual, manual_ip, port, node_sid, node,
node_found, ip, country, dot: up|unhealthy|down|unknown, ip_confirmed, ip_at, running, on_bridge, bridge:{summary,
confirmed}|null, dnd_pos, installed:{cli,gui,wslcli,chrome}, agy, menu:{bridge_node, shows_bridge, on_bridge_disabled,
on_bridge_why}}`. Секретов нет (ссылок/ключей мод и не хранит).

Фронт `src/main/mods/profiles/`: index.tsx (`mods-section-profiles`, `prof-*` шапка), Card.tsx (`prof-card-<id>[-btn-<kind>|
-menu|-sid|-logical|-name|-email|-geo|-bridge|-check]`, меню `prof-ctx-*` / `prof-dd-*`), dialogs.tsx (`prof-repin`,
`prof-picker`, `prof-delete`, `prof-tails`, `prof-job`, prompt/confirm), flows.ts, api.ts. e2e: main.modprofiles(.api).spec.ts.
