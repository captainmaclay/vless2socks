## Мод «Приложения» (#/mods/apps)
(агент mod_apps, 14.11.2026; Tk-образец - mods/apps/apps_console.py, apps_picker.py, apps_chain_chooser.py)

Раздел: `#/mods/apps[/<app sys>]` (sys - подсветка программы на 4 с, = FOCUS хоста), `#/mods/apps/chain/<cid>` - страница
«+ App.exe» цепочки. Фронт `src/main/mods/apps/*`, бэкенд `main_ui/mod_apps.py`, песочница `main_ui/sandbox/mod_apps.py`,
клиент порта мода `backend/apps_client.py`, команда мода `mods/apps/apps_web.py` (+1 ветка в `control_reply`).

Данные (settings.json "apps"/"chains") правит бэкенд, как веб Цепочек (server.py): live - `server.B.get/set_`,
"chains" - `chains_model.save_merged(prefer="mine")`, после записи `server.after_write()` (REFRESH хосту, моду apps,
моду chains). Рантайм мода (Watcher/TUN, задача планировщика, журнал, трафик, обновление) - live через порт мода
10197 `WEB <json>`; старый мод (UNKNOWN) -> `runtime.available=false, reason="old"`, редактирование работает.
Песочница - демо в памяти (state["mod_apps"]: Приложение1 / Discord + Telegram, Приложение2 / Steam, 3 цепочки,
2 избранных), рантайм замокан; ничего не запускается.

### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /mod/apps/state | | `{mode, mock, watcher, instances:[{id,name,auto,apps:[APP]}], nodes:[NODE], legacy, host_up, groups, workspaces, protos, chain_protos, chains_n, runtime, rev}` |
| GET | /mod/apps/log?after= | | `{lines:[{seq,ts,text,kind}]}` (лог мода + строки статуса); live 501/503 |
| POST | /mod/apps/action | `{op, ...}` | `{ok:true, status, cid?, sys?, iid?}`; вопрос: `{ok:false, confirm, title}` -> повтор с `confirmed:true` |
| POST | /mod/apps/hop_candidates | `{sys, index, replace, hops?}` | `{rows:[{hop,title,proto,node,reason}], current, protos, title}` (группы приложений только для звена 1; разрешённые первыми) |
| POST | /mod/apps/draft | `{sys, hops}` | VIEW черновика (имя «новая цепочка», can_left/can_right) |
| GET | /mod/apps/chooser?sys= | | `{items:[{id,name,view,owner,users,service,problem,clone,search}], current, title}` |
| GET | /mod/apps/hop_menu?sys=&index= | | `{sets:[{id,name,n}], current, current_name, sets_ok, fast, fast_ok, reserve, reserve_ok, new_types, new_label, count, service}` |
| GET | /mod/apps/wizard?step=1\|2&sys= | | `{items, types, reserve, title, head, new_label, new_title}` |
| POST | /mod/apps/set_candidates | `{types, reserve, sys?, index?}` | `{rows:[NODE + reason]}` (reason - почему нельзя в резерв) |
| GET | /mod/apps/capps?cid= | | `{chain, subtitle, rows:[{sys,name,exe,instance,others,path,found,source}]}` |
| POST | /mod/apps/probe | `{kind:proxy,sid}\|{kind:chain,cid}\|{kind:hop,sys,index,hops?}` | `{ok}` (live: generate_204 через локальный порт / CHECK мода chains; index -1 - порт цепочки, 0 - узлы bridge1) |
| POST | /mod/apps/reveal | `{path}` | live - server.open_path (только известные пути); песочница `{ok:false, mock, note}` |
| POST | /mod/apps/_sandbox | `{task?, code_stale?, chain_ok?, log?}` | только песочница (live 409) |

`op` действия: `watcher{on}`, `instance_add{name?}`, `instance_rename{iid,name}`, `instance_delete{iid}`,
`instance_auto{iid,on}`, `app_add{iid,exe,name?}`, `app_rename{sys,name}`, `app_delete{sys}`, `sub_set{sys,proto,proxies}`,
`sub_remove{sys,proto}`, `sub_move{sys,proto,delta}`, `sub_order{sys,order}`, `chain_create{sys,hops}`,
`chain_insert|chain_replace{sys,index,hop}`, `chain_remove_hop{sys,index}`, `chain_move_hop{sys,index,delta}`,
`chain_rename{sys,name}`, `chain_use{sys,cid}` (служебная On-Bridge -> копия), `chain_bind_set{sys,index,set}`,
`chain_new_set{sys,index,name,proxies,types}`, `chain_fast{sys,index,on}`, `chain_reserve{sys,index,on,confirmed?}`,
`fav_chain{sys,first:{id}|{new},second:{id}|{new},confirmed?}`, `capps_attach{cid,exe}`, `capps_detach{cid,sys}`,
`task{do:install|remove}`, `update`, `traffic{sys}` -> `{title,text,ports,tcp,udp,other,recent}`.
Ошибки: 404 нет программы/приложения/цепочки/звена, 422 плохие аргументы, 409 правило модели (hop_problem, последнее
звено, служебная цепочка, избранное), 501 мод старой версии, 503 мод не запущен.

### Команда порта мода (mods/apps/apps_web.py)
`WEB {"op":"state"}` -> `{ok, watcher, snapshot, task, host, code_stale, status:[...], log_seq}`; `log {after}` ->
`{lines}`; `task {do}` -> `{started}` (через `_ui`: install_task / remove_task без вопроса); `traffic {sys}`; `update` ->
`{started}` (update_now без вопроса - вопрос задаёт веб). unittest: tests/test_apps_web.py.

### SSE
`mod_apps` `{rev}` - опрос раз в 2 с, при смене данных или рантайма (фронт перечитывает state).
