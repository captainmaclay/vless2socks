# Мод "Цепочки" (chains) - общий бриф для сабагентов (08.11.2026)

Репо `C:\proj\vless2socks` (= `C:\myFiles\vless2socks`), ветка `feature/apps-mod` (незакоммиченная работа мода
"Приложения" + эта задача). Python для тестов - `.venv\Scripts\python.exe -X utf8 -m unittest tests.<модуль>`.
СПЕКА ЗАДАЧИ (прочитать целиком): `MODS_CONTRACT.md`, раздел `# Mod chains (Chains)` в конце файла; там же разделы
Stage 3, Stage 4 и `# Mod apps` - образец. Образец мода - `mods/apps` (окно, watcher, picker, тексты, протокол) и
`apps_model.py`. Бриф прошлой задачи с общими правилами - `build/apps_mod_brief.md` (раздел "Общие правила" действует).

## Задача пользователя (кратко)
Цепочки прокси `ПК -> bridge1 -> ... -> выход -> интернет`. Отдельный мод "⛓ Цепочки": карточка цепочки с
визуализацией звеньев слева направо, `( + )` слева и справа, глобус у каждого звена (зелёный/серый), общий глобус,
пинг последней проверки, выходной IP. Неизменный служебный id `chain-N` (в подсказке), пользовательское имя (авто,
двойной щелчок - переименовать), общее для модов. В моде "Приложения" у приложения кнопка "⛓ Цепочка" -
мини-редактор той же цепочки прямо там + "Расширенно…" -> мод Цепочки с FOCUS по id. Главный сценарий: bridge1 =
VLESS-группа приложения (`discord1.vless`), выход = WireGuard-прокси (провайдер блокирует WG напрямую).

## Уже сделано основным агентом (не менять без согласования)
- Спека в MODS_CONTRACT.md и README.md.
- `vless2socks/xray/config_builder.py`: On-Bridge для WireGuardServer (dialerProxy bridge-hop).
- Проверено вручную: xray с outbound wireguard + `streamSettings.sockopt.dialerProxy` на socks-outbound к
  127.0.0.1:1262 даёт рабочий туннель (handshake, выход 185.184.195.70) - схема рантайма рабочая.

## Интерфейсы (договор между сабагентами; сигнатуры обязательны, тела - ваши)

### `chains_model.py` (корень, без tkinter) - владелец A
```python
SETTINGS_KEY = "chains"; VERSION = 1; MAX_NAME_LEN = 40; MAX_HOPS = 8; MOD_ID = "chains"
CHAIN_PORTS = range(1900, 2000); HTTP_OFFSET = 10000
CHAIN_PROTOS = ("vless", "wireguard", "socks5")          # разрешены на звеньях 2..N
def empty() -> dict
def normalize(raw) -> dict                                # никогда не бросает
def load(get=None) -> dict; def save(data, set_=None) -> dict
def find(data, cid) -> Optional[dict]
def hop(kind: str, ref: str) -> dict                      # {"kind": "proxy"|"group", "ref": ...}
def new_chain(data, hops=(), name="", owner="", auto=True, nodes=(), apps_data=None, app_name="") -> dict
    # id chain-<counter+1>, имя auto_name при пустом, добавляет в data["chains"], возвращает запись
def auto_name(data, hops, nodes=(), apps_data=None, app_name="") -> str
def rename(data, cid, name) -> str                        # обрезка до 40, пустое -> ValueError
def remove_chain(data, cid) -> bool
def insert_hop(chain, index, hop) -> None; def replace_hop(chain, index, hop) -> None
def remove_hop(chain, index) -> bool                      # не даёт удалить последнее звено
def move_hop(chain, index, delta) -> bool
def hop_problem(hops, index, hop, nodes=(), apps_data=None) -> str   # "" - можно; иначе причина по-русски
def can_add(chain, side: str, nodes=(), apps_data=None) -> tuple[bool, str]   # side "left"/"right"
def role(index: int, count: int) -> str                   # "bridge1", "bridge2", ..., последнее - "выход"
def hop_title(hop, nodes=(), apps_data=None) -> str       # группа: "Discord · VLESS"; прокси: имя узла; нет - ref
def hop_proto(hop, nodes=(), apps_data=None) -> str       # группа: её proto; прокси: NODE "proto"
def hop1_candidates(chain, nodes, apps_data=None) -> list[tuple[str, int, bool]]   # (sid, port, running) по порядку
def allocate_port(data, cid, node_ports=(), is_free=None) -> int    # из CHAIN_PORTS, сохраняет в записи
def http_port(port: int) -> int
def ports(data) -> dict[str, int]
def users(apps_data, cid) -> list[str]                    # "Приложение1 › Discord" - кто использует
def needed(data, apps_data) -> list[str]                  # auto + используемые приложениями с auto при apps watcher
def state_path() -> Path                                  # runtime/mods/chains/state.json (mod_host.runtime_dir)
def load_state() -> dict; def save_state(state: dict) -> None
def notify(source: str, send=None) -> None                # host IPC REFRESH + REFRESH другому моду (apps/chains)
```
### `vless2socks/chain_runtime.py` - владелец A
```python
class ChainError(RuntimeError)
def build_chain_config(chain: dict, hop1_port: int, urls: list[str], probe_ports: list[int]) -> dict
    # urls - URL звеньев 2..N по порядку; probe_ports - по одному на звено (len == len(hops))
def signature(chain: dict, via: int, urls: list[str]) -> str   # хэш, URL не в открытом виде
def free_port() -> int
class ChainProcess:
    def __init__(self, chain_id: str, runtime_dir: Path, xray: Optional[Path] = None, popen=subprocess.Popen)
    def start(self, config: dict) -> None      # пишет config.json и pid, CREATE_NO_WINDOW, ждёт порт <= 5 с
    def stop(self) -> None; def running(self) -> bool; pid: Optional[int]
def kill_orphans(runtime_dir: Path) -> int     # убить xray из pid-файлов прошлого запуска мода
def probe(port: int, timeout: float = 8.0) -> tuple[bool, Optional[int]]   # generate_204 через SOCKS5, мс
def exit_ip(port: int, timeout: float = 10.0) -> dict                    # {"ip","country","flag"} или {}
```
### Хост - владелец A
IPC `NODE_CONF <sid>` -> `{"ok":true,"sid","name","proto","url"}` / ошибка "no such node"; в `gui._ipc_node_command`,
`vless2socks/ipc_server.py` (список команд, QUIET - URL не логировать), `mod_host.HOST_IPC_COMMANDS`.

### `chain_strip.py` (корень, tkinter) - владелец B
```python
@dataclass
class HopView: role: str; title: str; proto: str; ok: Optional[bool]; note: str = ""; error: str = ""
@dataclass
class ChainView:
    id: str; name: str; hops: list[HopView]; ok: Optional[bool]; ping_ms: Optional[int] = None
    ip: str = ""; flag: str = ""; at: str = ""; error: str = ""; port: int = 0; running: bool = False
    can_left: tuple = (True, ""); can_right: tuple = (True, "")
class ChainStrip(tk.Frame):
    def __init__(self, master, view: ChainView, *, compact: bool = False, on_add_left=None, on_add_right=None,
                 on_hop_click=None, on_hop_menu=None, on_rename=None, colors: Optional[dict] = None)
        # on_hop_click(index); on_hop_menu(index, event); on_rename(new_name) - двойной щелчок по имени
        # имя с подсказкой "Служебный id: <id>"; глобусы: ok True - зелёный, иначе серый
    def update_view(self, view: ChainView) -> None
def view_of(chain: dict, state: dict, nodes=(), apps_data=None) -> ChainView   # сборка из модели и state.json
```
### Мод `mods/chains` - владелец B
manifest (id chains, порт 10196, api 2, service), `main.py`, `chains_console.py`, `chains_watcher.py`,
`chains_host.py`, `chains_picker.py` (выбор звена; можно по образцу apps_picker, свой код), `chains_texts.py`.
Протокол: PING SHOW VERSION QUIT REFRESH EVENT FOCUS NEW START STOP STATE (см. спеку).

### Мод "Приложения" и сборка - владелец C
`apps_model.py`: тип подгруппы `("chain", "Цепочка")`, `rules(data, nodes, only_auto=True, chains=None)` берёт
порты цепочек из `chains_model.ports` (+ state), подписи `Discord · ⛓ <имя цепочки>`; `mods/apps/*`: кнопка
"⛓ Цепочка" у приложения, мини-редактор на `chain_strip.ChainStrip(compact=True)`, создание цепочки через
`chains_model.new_chain` (bridge1 = группа `<app>.vless`, выход - выбранный прокси) с подгруппой chain первой,
"Расширенно…" -> `mod_host.open_mod(find("chains"))` + `send_control(..., "FOCUS <id>")`, REFRESH из chains;
`vless2socks.spec` MOD_IMPORTS; `tests/__init__.py` - порт 10196 и `V2S_MOD_PORT_CHAINS` изолированы, `mods/chains`
в sys.path. Пока B пишет chain_strip, C может временно опираться на договорную сигнатуру выше.

## Общие правила (дополнение к build/apps_mod_brief.md)
- Не коммитить, не пушить. Не трогать рабочую программу vless2socks, её процессы (в т.ч. сотни xray узлов!), порты
  10196-10199 и 1015-1400, settings.json / instances.json пользователя. Тесты изолируют данные (tests/__init__.py).
- Живые проверки рантайма можно: свой xray на свободных портах из диапазона 21000-21999 (НЕ 1900-1999), мост
  пользователя 127.0.0.1:1262 только на чтение (как SOCKS), убивать ТОЛЬКО свои процессы по pid. Ключи и URL в
  отчётах и логах не печатать.
- GUI-проверки только в фоне (скилл gui-background-tests): Tk-окна withdraw / alpha 0, без фокуса, скриншоты рендером
  окна (tools/ui_shot.py), никогда снимком экрана.
- Править только свои файлы (владелец выше). Нужна правка чужого - предложение в отчёте.
- Тексты UI и комментарии по-русски, прямые кавычки, дефис, без ёлочек и длинных тире. CRLF-файлы писать в текстовом
  режиме, не смешивать окончания строк.
- Прогресс: `python -I C:/Users/Admin/.claude-6/skills/progress-status/scripts/progress.py stage <n>` дописывать к
  командам при смене этапа не нужно - этапы двигает основной агент.
- В конце: отчёт - файлы, что сделано, тесты (команда и результат), отклонения от договора, предложения по чужим файлам.
