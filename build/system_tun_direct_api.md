# API ядра: набор "Главный узел - прямые" (для сабагентов H и D)

Зафиксировано 16.11.2026 сабагентом A2. Сигнатуры ниже не меняются.

## 0. Состояние чужих теперь зон (сделано A2 до сужения задачи - файлы целостны, тесты зелёные)
- `host_web\settings.py` - УЖЕ дописан: ops `settings.system_tun_get / _set / _direct_refresh / _direct_add /
  _direct_remove / _bypass`, функции `system_tun_snapshot(app)`, `system_tun_set(app, vals)`, ключ `"system_tun"` в
  `snapshot()` (ответ `settings.get`). Тесты этих ops лежат в `tests\test_system_tun_direct_set.py` (класс
  `HostWebTest`), `tests\test_host_web_settings.py` не тронут. H может оставить, переписать на фасад из п. 2 или
  перенести тесты - как решит; сейчас `system_tun_snapshot` отдаёт свой формат (`direct_set.items`, `probe`,
  `candidates`), а не вид из п. 2.
- `MODS_CONTRACT.md` (раздел "System TUN / главный узел") и `build\system_tun_brief.md` (раздел "Дополнение: набор
  Главный узел - прямые") - УЖЕ дописаны. D может править/сверять; про фасад п. 2 там ещё не сказано.

## 1. Где хранится набор
- settings.json -> `"chains"` -> `"sets"`: обычный набор Избранного (id `set-<N>`, выдаётся при создании, НЕ
  фиксированный - брать через `chains_model.direct_set(data)["id"]`), у которого
  `"service": "system_tun_direct"` (`chains_model.SERVICE_DIRECT_SET`),
  `"name": "Главный узел - прямые"` (`chains_model.DIRECT_SET_NAME`), `"type": "vless"`, `"types": ["vless"]`,
  `"proxies": [sid, ...]` (состав), `"auto": [sid, ...]` (добавленные пробой). Узел из "proxies", которого нет в
  "auto", - ручной (manual).
- Последняя проба: `runtime\system_tun_direct.json` (`{"at": epoch, "reason", "net": [ip, gw], "results": {sid:
  {"ok", "ms", "error", "at"}}, "asked", "alive", "error"}`; без секретов). Запрос пробы из другого процесса:
  файл-флаг `runtime\system_tun_direct.request`.
- Hop 1 цепочки главного узла (`"service": "system_tun"`): по умолчанию `"sets": [<id набора>]`, `"pool"` = состав
  набора. Наборы, выбранные пользователем для hop 1, сохраняются (17.11.2026, `chains_model.main_hop1_user_sets`):
  к набору прямых привязывается только hop 1 без наборов. Уточнение 17.11.2026 (решение пользователя): если мёртв
  весь пул выбранных наборов, Watcher временно берёт узел набора прямых (`chains_watcher._fallback_via`, только в
  памяти: ref в settings.json не переписывается, via = порт запасного, error состояния - ключ `main_fallback`);
  выбранные наборы перепроверяются раз в 120 s (`FALLBACK_RECHECK_S`), при успехе - возврат на них; мёртвый
  запасной помечается плохим и сразу берётся следующий. При своих наборах `system_tun_direct_sids` включает и узлы
  набора прямых.
- `ensure_direct_set` (17.11.2026): если набора с service нет, а есть набор VLESS с именем
  `DIRECT_SET_NAME`, ему возвращаются `"service": "system_tun_direct"` и `"auto": []` (все члены - ручные) вместо
  создания дубля "Главный узел - прямые 2".

## 2. Фасад для host_web / Tk: модуль `system_tun_direct.py` (корень проекта)
`app` - объект gui.VlessApp (или фейк с `instances`; методы `_system_tun_nodes`, `_system_tun_prober`,
`system_tun_reprobe`, `_system_tun_tick`, `_system_tun_notify_mods` используются, если есть). Вызывать в потоке Tk
(как все ops host_web с tk=True). Ни одна функция не блокирует: проба идёт в фоне.

```python
def view(app) -> dict
```
Вид набора:
```json
{"nodes": [{"sid": "Proxy-42", "name": "kz2", "host": "kz2.un1.pro", "port": 443,
            "mode": "auto" | "manual", "ok": true | false | null, "ms": 123 | null,
            "checked": "2026-11-16T16:10:00+03:00" | null}],
 "probing": false, "checked": "2026-11-16T16:10:00+03:00" | null,
 "alive": 3, "warning": "", "error": ""}
```
- `nodes` - состав набора в его порядке; `ok` / `ms` / `checked` - результат последней пробы узла (null - узел ещё
  не опрашивался); `host`, `port` - сервер из ссылки узла (без секретов).
- `probing` - проба идёт сейчас; `checked` - время последней завершённой пробы (ISO 8601 с поясом), null - не было.
- `alive` - сколько узлов набора прошли последнюю пробу (ok == true).
- `error` = `"нет узлов, работающих напрямую"` (`chains_model.NO_DIRECT`) при пустом наборе; иначе текст ошибки
  последней пробы ("нет физического адаптера (сеть не подключена)", "не найден xray (bin/xray-direct.exe)") или "".
- `warning` = `chains_model.DIRECT_FEW` ("в наборе прямых только один рабочий узел - у главного узла нет резерва"),
  когда набор не пуст и живых меньше 2 (узлы без результата пробы считаются живыми, пока не проверены); иначе "".

```python
def refresh(app) -> dict          # запустить перепроверку в фоне; вид из view() с "probing": true
def add(app, sid: str) -> dict    # добавить узел вручную (manual); вид из view()
def remove(app, sid: str) -> dict # убрать узел из набора (ручной или auto); вид из view()
def candidates(app) -> list[dict] # VLESS-узлы вне набора: [{"sid", "name", "host", "port", "ok": bool|null}]
```
- `refresh`: работает и при выключенной опции (набор наполняется, ничего не запускается); если проба уже идёт -
  вторую не запускает, просто возвращает вид с `probing: true`. Результат попадает в набор сам (поток Tk,
  `gui.VlessApp._system_tun_probe_done`), читать повторным `view(app)`.
- `add`: `ValueError("нет узла <sid>")` - нет такого узла; `ValueError("в набор прямых добавляются только узлы
  VLESS")` - не VLESS. Узел auto становится manual. Сохраняет settings (save_merged), шлёт REFRESH модам, даёт хосту
  тик.
- `remove`: `KeyError(sid)` - узла нет в наборе. Убранный auto-узел вернётся при следующей пробе, если жив.

## 3. Модель: `chains_model.py`
```python
SERVICE_DIRECT_SET = "system_tun_direct"; DIRECT_SET_NAME = "Главный узел - прямые"; DIRECT_SET_TYPE = "vless"
NO_DIRECT = "нет узлов, работающих напрямую"
DIRECT_FEW = "в наборе прямых только один рабочий узел - у главного узла нет резерва"
DIRECT_SET_LOCKED = "служебный набор \"Главный узел - прямые\" удалить нельзя"   # remove_set -> ValueError

def direct_set(data) -> Optional[dict]                      # сам набор или None
def ensure_direct_set(data) -> tuple[dict, bool]            # (набор, создан)
def direct_set_sids(data, nodes=()) -> list[str]            # состав; с nodes - только известные VLESS
def direct_set_mode(data, sid) -> str                       # "auto" | "manual" | ""
def direct_set_add(data, sid, nodes=()) -> dict             # вручную; ValueError; возвращает набор
def direct_set_remove(data, sid) -> bool                    # False - не был в наборе
def direct_probe_candidates(nodes) -> list[str]             # кого опрашивает проба: все VLESS
def apply_direct_probe(data, results: dict[str, bool], nodes=()) -> dict
    # {"added": [sid], "removed": [sid], "alive": int, "outage": bool, "changed": bool}
    # жив -> auto; auto не прошёл -> убран; manual не убирается; узла больше нет -> убран;
    # не ответил ни один (outage) -> ничего не убирается
def system_tun_problem(data, nodes=()) -> str               # "" | NO_DIRECT | "главный узел ещё не создан"
def direct_set_view(data, nodes=(), servers=None, probe=None) -> dict
    # низкоуровневый вид: {"set", "name", "items": [{"sid","name","host","port","mode","ok","ms","error","at"}],
    #  "total", "manual", "alive" (None - проб не было), "problem", "warning"}
def ensure_system_tun_chain(data, nodes=(), port=None, enabled=None, create=True) -> tuple[Optional[dict], bool]
    # при enabled и create создаёт набор; цепочку - только когда набор не пуст; hop 1 без наборов -> набор
    # прямых; наборы пользователя у hop 1 не трогает (17.11.2026)
def main_hop1_user_sets(data, chain=None) -> list[str]     # наборы пользователя у hop 1; [] - умолчание (прямые)
def system_tun_direct_sids(data, nodes=()) -> list[str]     # hop 1: узлы набора прямых / при наборе пользователя -
                                                            # весь пул hop 1 (+ сокетные звенья, сабы)
def leakguard_state(...)                                    # pool и direct[kind=main] = узлы набора;
                                                            # "enabled": false при пустом наборе
def needed(data, apps_data)                                 # главный узел нужен: опция вкл И набор не пуст
```

## 4. Проба: `vless2socks\direct_probe.py`
```python
PROBE_TIMEOUT_S = 8.0; PERIOD_S = 1800.0; RETRY_EMPTY_S = 300.0; NET_POLL_S = 30.0
def probe_nodes(nodes: list[{"sid","url"}], *, prober=None, timeout=8.0) -> dict[str, {"ok","ms","error"}]
class XrayDirectProber(xray=None, send_through=None, popen=subprocess.Popen, request=http_204_via_socks)
    # __call__(nodes, timeout) -> {sid: {"ok","ms","error"}}; временные bin\xray-direct.exe, sendThrough = физ. IP
def http_204_via_socks(port, timeout=8.0, host="www.google.com", path="/generate_204") -> (ok, ms, error)
def network_signature() -> tuple[str, str]                  # (физ. IP, шлюз); ("", "") - нет
def clean_env(env=None) -> dict                             # без *_PROXY
def load_state(path=None) -> dict; def save_state(state, path=None) -> None
def request_refresh(path=None) -> bool                      # файл-флаг "проверь сейчас" (из любого процесса)
class Controller(prober=None, path=None, request=None, clock=time.time, network=network_signature,
                 period=PERIOD_S, retry_empty=RETRY_EMPTY_S, timeout=PROBE_TIMEOUT_S)
    .running: bool; .state() -> dict (load_state + "running", "run_reason", "started", "next")
    .poll_network() -> None; .due() -> "" | "manual" | "first" | "network" | "period"; .ask() -> None
    .run(nodes, reason="manual") -> dict; .start(nodes, reason, done=None) -> bool
def controller() -> Controller                              # один на процесс хоста
```

## 5. Хост: `gui.VlessApp`
```python
def system_tun_reprobe(self) -> bool        # "проверить сейчас"; False - уже идёт / нет модуля пробы
def _system_tun_probe_tick(self, nodes) -> bool   # из _system_tun_tick: запуск пробы, когда due()
def _system_tun_probe_done(self, state) -> None   # поток Tk: apply_direct_probe + ensure chain + REFRESH
def _system_tun_notify_mods(self) -> None
@staticmethod def _system_tun_prober() -> Controller | None
self._system_tun_problem: str               # "" или NO_DIRECT (главный узел и TUN не подняты)
```

## 6. Важно для W (песочница web UI)
`ensure_system_tun_chain` больше не создаёт цепочку при пустом наборе. В песочнице webui_proto (без хоста и пробы)
перед `ensure` надо наполнить набор, например `cm.apply_direct_probe(data, {sid: True for sid in
cm.direct_probe_candidates(nodes)}, nodes)`, иначе главный узел в демо не появится (e2e ui.systun / api.systun).
`DELETE /api/sets/{id}` служебного набора теперь даёт ValueError (в server.py это уже 409).

## 7. runtime\system_tun.json: поле "probe" (добавлено 16.11.2026 после фиксации API; сигнатуры п. 2 не менялись)
`chains_model.leakguard_state(data, setting, servers, xray="", resolve=None, nodes=(), node_flags=(),
direct_xray="", probe: Optional[bool] = None)` - новый необязательный параметр `probe` (None = setting["enabled"]).
В файле новое поле:
```json
"probe": [{"sid": "Proxy-42", "host": "kz2.un1.pro", "port": 443, "ips": ["1.2.3.4"]}, ...]
```
- Это ВСЕ кандидаты пробы (`chains_model.direct_probe_candidates` = все VLESS-узлы): адреса, к которым
  bin\xray-direct.exe ходит во время пробы. Формат элемента и правила резолва `ips` - те же, что у `pool`
  (A-записи на момент записи, отсортированы, без повторов; IP-адрес вместо имени - он сам; не резолвится - []).
- Пишется, пока опция включена в настройках (settings "system_tun" "enabled": true), В ТОМ ЧИСЛЕ когда набор
  прямых пуст и главный узел не поднят. В этом случае в файле: `"enabled": false`, `"pool": []`, в `"direct"` нет строк
  kind=main (строки узлов / цепочек с tun_bypass остаются, если такие есть), но `"direct_xray"` (путь к
  bin\xray-direct.exe) и `"tun_name"`, `"port"` заполнены, `"probe"` - полный список. LeakGuard по этому полю
  разрешает xray-direct.exe адреса probe[], чтобы проба прошла и набор наполнился.
- Опция выключена в настройках: `"probe": []`, `"direct_xray": ""` (как раньше).
- Файл переписывается при изменении состава кандидатов или их серверов (и раз в 300 с - смена A-записей).
- Хост: `gui.VlessApp._system_tun_tick` передаёт в `_system_tun_state` настройку с `"wanted": true`, когда опция
  включена, а главный узел не поднят (служебный ключ, в файл не попадает).
