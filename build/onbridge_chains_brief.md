# Этап 2: On-Bridge на цепочках - бриф для сабагентов (08.11.2026)

Репо `C:\proj\vless2socks` (= `C:\myFiles\vless2socks`), ветка `feature/apps-mod`, всё незакоммичено (работа модов
"Приложения" и "Цепочки"). Python для тестов: `.venv\Scripts\python.exe -X utf8 -m unittest tests.<модуль>`; полный
прогон `.venv\Scripts\python.exe -X utf8 run_tests.py --all` (~9 мин) - его делает основной агент, вы гоняете свои
модули. Прочитать: `MODS_CONTRACT.md` раздел `# Mod chains (Chains)` целиком (особенно "Exit node", "Node hop",
"Hop auto-pick"), `SYSTEM_PROFILE_SPEC.md` раздел 15 (классический Bridge / On-Bridge), бриф
`build/chains_mod_brief.md` (раздел "Общие правила").

## Задача пользователя
В Обзоре vless2socks вместо классического On-Bridge работают цепочки. Существующие связки On-Bridge переносятся на
новую архитектуру. Решения пользователя 08.11.2026:
1. У каждого On-Bridge-узла СВОЯ служебная цепочка "On-Bridge · <имя узла>": звено 1 (bridge1) - мост с
   автоподбором из группы 🌉 Bridge (прокси с флагом `bridge` в instances.json; выбранный пользователем мост
   `pref` - первым), звено 2 - сам узел в режиме узла (node hop: свой сокет, свой ключ, выходной IP тот же; узел
   едет по мосту цепочки через `chain_bridge`, как выходной узел сейчас).
2. Нет живого моста - узел ВСЕГДА ждёт мост, напрямую не ходит (strict; chain_bridge и так строгий).
3. Классический код On-Bridge остаётся для отката, но в UI Обзора больше не предлагается. Перенос - с бэкапом
   `instances.json` и `settings.json`, откат - восстановлением бэкапа.
4. Флаг "🌉 Bridge" остаётся: им отмечают мосты; новый мост сам попадает в пулы всех служебных цепочек, снятый -
   уходит.

## Договор (сигнатуры обязательны, тела - ваши)

### chains_model.py (владелец A)
```python
SERVICE_ONBRIDGE = "on_bridge"
# Поля цепочки (normalize сохраняет, для обычных цепочек отсутствуют / ""):
#   "service": "on_bridge"   - служебная цепочка On-Bridge узла
#   "node": "<sid>"          - чей это On-Bridge (звено 2)
# Звено 1 служебной цепочки:
#   {"kind": "proxy", "ref": "<мост сейчас>", "auto": true, "pool": [...],
#    "pool_source": "bridge", "pool_exclude": [sid, ...], "pref": "<sid>" | ""}
#   pool_source "bridge" = пул динамический: все узлы с NODE_LIST "bridge": true (в порядке NODE_LIST), pref
#   первым, минус pool_exclude, минус сам узел; "pool" хранит последний вычисленный (для показа).
def is_service(chain) -> bool
def onbridge_chain(data, node_sid) -> Optional[dict]
def bridge_sids(nodes) -> list[str]                       # NODE_LIST "bridge": true
def effective_pool(hop, nodes, own: str = "") -> list[str]
def make_onbridge_chain(data, node_sid, nodes=(), pref="", exclude=()) -> dict
    # создаёт (или возвращает существующую): id chain-N как обычно, name "On-Bridge · <имя узла>",
    # named True (имя служебное, не автоимя), auto True, owner "", hops [мост, узел], node_hop 1, exit_node True,
    # ref звена 1 = pref, иначе первый из effective_pool, иначе "" нельзя - тогда первый bridge_sids; без мостов -
    # ValueError("нет мостов: отметьте прокси флагом 🌉 Bridge")
def set_onbridge_pool(data, node_sid, pref="", exclude=()) -> dict   # меняет pref / exclude, возвращает цепочку
def remove_onbridge_chain(data, node_sid) -> bool
```
- `decide_node_hop`: у служебной цепочки всегда 1 (узел звена 2 - узел, независимо от протокола и занятости).
- `pool_candidates(chain, 0, ...)` и автоподбор звена 1 берут `effective_pool`.
- `hop_problem` / `can_add`: служебную цепочку из окна цепочек можно смотреть, но звенья 2 нельзя менять
  (запрет с причиной "служебная цепочка On-Bridge: меняется из Обзора"); звено 1 - через пул.
- Узел AmneziaWG / OpenVPN ехать по мосту цепочки не умеет (свой процесс) - `make_onbridge_chain` ValueError
  с причиной ("AmneziaWG: On-Bridge через цепочку пока не поддерживается").

### mods/chains (владелец A)
- Watcher: служебная цепочка - как обычная в режиме узла (NODE_CHAIN_BRIDGE, NODE_START, NODE_RESTART после
  рестарта цепочки), звено 1 - автоподбор из effective_pool по наименьшему пингу при падении (и когда текущий мост
  ушёл из пула: снят флаг Bridge / исключён). Нет живого моста - ждать (ошибка "нет живого моста", узел остаётся
  на мосту цепочки = без связи; это решение пользователя).
- Окно цепочек: служебные цепочки показываются (с пометкой "служебная · On-Bridge узла <имя>"), удалять можно
  (спросить), менять звено 2 нельзя. Мод "Приложения": служебные цепочки НЕ предлагаются в "Выбрать ▾"
  (`apps_console.chain_choices`) - это тоже A.

### Хост gui.py (владелец B)
- NODE_LIST: у каждого узла `"bridge": bool` (флаг Bridge) - `_node_dict`.
- Обзор, ПКМ карточки прокси: вместо "↪ On-Bridge" - "⛓ On-Bridge через цепочку" (галочка = есть служебная
  цепочка этого узла): включение -> `chains_model.make_onbridge_chain` + save + REFRESH моду chains (в фоне!
  НЕ вызывать `chains_model.notify` с GUI-потока - он шлёт IPC самому хосту); выключение -> remove + save +
  REFRESH (Watcher мода снимет chain_bridge сам). Мод chains не запущен / не установлен - сообщение в журнал.
- "🌉 Настройка bridge…" (ПКМ, клик по части моста на карточке) -> новое модальное окно хоста (свой модуль
  `onbridge_dialog.py` в корне, хост НЕ импортирует mods/): список мостов группы 🌉 Bridge с галочками (снятые ->
  pool_exclude), выбор предпочтительного (pref, радио), кнопка "Расширенно…" (open_mod chains + FOCUS <id>).
  Сохранение -> `set_onbridge_pool`.
- Карточка: бейдж "⛓ On-Bridge · <мост сейчас> :<порт>" (мост = ref звена 1 из chains, порт моста - из узла);
  меню выбранных прокси - массово вкл / выкл; карточка SystemProfile - то же для закреплённого узла; строка
  топологии "через мост: N" считает узлы со служебной цепочкой; Check IP + 🌉 - IP моста через порт моста цепочки.
- Вкладка прокси: флажок "↪ On-Bridge" заменить на "⛓ On-Bridge через цепочку" (то же действие).
- Перенос: пункт меню (Обзор / Options - на ваш выбор, видимый) "Перенести On-Bridge на цепочки…" и IPC-команда
  `ONBRIDGE_MIGRATE [--dry-run]` -> `onbridge_migrate.migrate(...)` (модуль C) с ЖИВЫМИ cfg узлов GUI, затем
  обычное сохранение instances.json (путь GUI), сохранение chains, REFRESH моду chains. Подтверждение перед
  переносом (окно со списком из `onbridge_migrate.plan`). Узлы НЕ перезапускать - перезапуск сделает Watcher мода
  (NODE_CHAIN_BRIDGE перезапускает запущенный узел); но ВЫ ничего живого не запускаете.
- Классический путь (`is_on_bridge`, bridge_pref, quick pick, rotation) остаётся в коде; узел со служебной
  цепочкой классику не использует (rides_chain уже это даёт после NODE_CHAIN_BRIDGE).

### onbridge_migrate.py (корень, владелец C)
```python
def plan(cfgs: list[dict], chains_data: dict, nodes: list[dict]) -> list[dict]
    # по узлам с cfg "on_bridge": true и без "bridge": true: {"sid", "name", "port", "pref": sid|"" (из
    # bridge_pref = порт моста -> sid), "action": "chain" | "skip", "why": ""|причина} (AWG/OpenVPN, нет sid,
    # уже есть служебная цепочка - "skip" с причиной)
def migrate(cfgs: list[dict], chains_data: dict, nodes: list[dict], dry_run: bool = False) -> list[dict]
    # выполняет plan: chains_model.make_onbridge_chain(...) в chains_data; у перенесённых cfg["on_bridge"] = False,
    # cfg["on_bridge_migrated"] = "<дата-время>"; bridge_pref / bridge_strict не трогает (откат). Возвращает plan
    # с итогом ("done" / "skip" / "error: ...").
def backup(instances_path, settings_path, root=None) -> Path   # backups/onbridge_<YYYYmmdd_HHMMSS>/ копии
def rollback(backup_dir, instances_path, settings_path) -> None
# CLI: python onbridge_migrate.py --plan | --rollback <dir>  (--plan читает instances.json + settings.json
# только на чтение и печатает план; сам перенос - только через GUI / IPC, т.к. GUI держит instances.json в памяти)
```
- `nodes` = NODE_LIST-подобные dict ({"sid", "name", "port", "proto", "running", "bridge"}); у C есть хелпер
  `nodes_from_cfgs(cfgs)` для CLI и тестов (sid из cfg["sid"], порт из listen, proto из URL / типа).
- C также пишет документацию: `SYSTEM_PROFILE_SPEC.md` новый раздел 15.6 "On-Bridge через цепочки",
  `MODS_CONTRACT.md` раздел "On-Bridge via chains (stage 2)" в конце раздела цепочек, README (en/ru, пункт в
  разделе Chains / Цепочки). Опираться на договор выше; что A и B сделают иначе - основной агент поправит.

## Общие правила (обязательны)
- Не коммитить, не пушить. НЕ трогать рабочую программу пользователя (gui.py-процесс, моды, ~180 xray узлов,
  порты 10196-10199, 1015-1400, 1900-2099), его `instances.json` / `settings.json` (тесты изолированы
  `tests/__init__.py`). Ничего не перезапускать. Живые проверки - только свои процессы на портах 21000-21999.
- Править только свои файлы (владельцы выше; тесты - свои новые файлы или свои классы в своих тестовых модулях:
  A - tests/test_chains_model.py, test_chains_mod.py, test_chain_strip.py, test_apps_mod.py; B -
  tests/test_onbridge_host.py (новый) и точечно существующие тесты gui, если ваши изменения их ломают; C -
  tests/test_onbridge_migrate.py (новый)). Нужна правка чужого файла - предложение в отчёте.
- GUI-проверки только в фоне (скилл gui-background-tests): окна withdraw / alpha 0, без фокуса, скриншоты
  рендером окна (`tools/ui_shot.py`: show_invisible + grab; у Toplevel снять transient), никогда снимок экрана.
- Окончания строк: часть файлов CRLF (gui.py? проверьте), писать сохраняя окончания (читать newline="", заменять,
  писать обратно тем же). Не смешивать.
- Тексты UI по-русски (и en, где есть таблица текстов), прямые кавычки, дефис, без ёлочек и длинных тире.
- Ключи WG / URL прокси в логах и отчётах не печатать.
- В конце отчёт: файлы, что сделано, тесты (команда и результат), отклонения от договора, предложения по чужим
  файлам.
