# Specification: System TUN (`v2s-system`), Dual Main Nodes & Hairpin Prevention (`system-tun-and-main-nodes`)

## Purpose

Описывает архитектуру системного туннеля Windows (`vless2socks/system_tun.py`, `gui.py`, `chains_model.py`, `settings_manager.py`): конфигурацию адаптера `v2s-system` на базе `mihomo` со стандартным **`TUN_MTU = 1500`**, отказоустойчивую `fallback`-группу `v2s-main` по живым резервным цепочкам (`Р1`/`Р2` и второму Главному узлу), беспетлевую маршрутизацию DNS (`redir-host`, `direct_hosts`, DoH `#v2s-main`), горячее обновление правил без повторного UAC с подавлением лишних перезагрузок `mihomo` при мелких обновлениях `hosts`, быстрый сигнал смены физической сети (`runtime/mods/chains/net_changed.ts`), архитектуру **Двойного Главного узла** (`Главный узел` слот 1 `:1888` и `Главный узел 2` слот 2 `:1889` с управляемыми режимами `3×VLESS → AWG`, `3×AWG → AWG`, `2×AWG → 2×AWG`), а также защиту от самоперехвата (hairpin storm) и рекурсивных петель через `v2s-system`.

---

## 1. Architecture & Routing Model

```mermaid
flowchart TD
    OS["Весь IPv4 трафик Windows\n(0.0.0.0/1 + 128.0.0.0/1)"] --> TUN["Адаптер v2s-system (mihomo)\nTUN_MTU = 1500, redir-host DNS\n198.19.0.1/30"]
    TUN -- "1. LAN_NETS (IP-CIDR, no-resolve)" --> Direct["v2s-direct\n(interface-name: физ. адаптер)"]
    TUN -- "2. PROCESS-PATH: bin\\xray-direct.exe\n+ прямые AWG бинарники" --> Direct
    TUN -- "3. PROCESS-NAME (правила мода Приложения)" --> AppSocks["socks-<port> / fallback app-<grp>"]
    TUN -- "4. MATCH (всё остальное + DoH #v2s-main, killswitch)" --> MainSocks["v2s-main\nодиночный SOCKS5 :1888/:1889\nили fallback-группа:\nv2s-main-primary + v2s-main-fb-1..N\n(живые Р1 / Р2 / второй Главный)"]

    subgraph DualMain["Двойной Главный узел (settings.system_tun)"]
        Slot1["Главный узел (Слот 1, :1888)\nmode: manual | 3xVLESS->AWG | 3xAWG->AWG | 2xAWG->2xAWG"]
        Slot2["Главный узел 2 (Слот 2, :1889)\nmode2: manual | 3xVLESS->AWG | 3xAWG->AWG | 2xAWG->2xAWG"]
    end
    MainSocks --> DualMain
    Chains["Цепочки (Through Главный TUN / via-main / @main)"] --> |"chains_main_port()\n(chains_slot = 1 или 2)"| DualMain
```

### 1.1. Конфигурация `v2s-system` и стандартный `TUN_MTU = 1500` (`vless2socks/system_tun.py`)
- **Адаптер и маршруты:** `mihomo` поднимает интерфейс `v2s-system` с адресом из `TUN_FAKE_RANGE = "198.19.0.1/16"` (не пересекается с `198.18.0.1/30` у `v2s-apps`) и маршрутами `0.0.0.0/1` + `128.0.0.0/1`. При одновременной работе с `v2s-apps` четыре маршрута `/2` поприложенческого TUN имеют более длинный префикс и приоритетнее `/1`.
- **Антифрагментационный `TUN_MTU = 1500`:** MTU адаптера `v2s-system` жёстко равен **`1500`** (отказ от jumbo-кадров `9000`, которые нарезались стеком на 7–8 внутренних пакетов WireGuard за одну запись и вызывали переполнение UDP-очередей при скачивании крупных файлов).
- **Killswitch и отсутствие `strict-route`:** правило `MATCH,v2s-main` направляет весь неисключённый трафик строго в SOCKS5 Главного узла; если Главный узел недоступен, трафик блокируется и никогда не утекает напрямую. Флаг `strict-route` выключен (`False`), чтобы WFP-фильтры `mihomo` не конфликтовали с `LeakGuard` и не оставляли систему без LAN-DNS.
- **Беспетлевой DNS (`redir-host` + `hosts` + DoH):**
  - `enhanced-mode: "redir-host"` (приложения получают реальные IPv4-адреса, без `fake-ip`).
  - Обычные DNS-запросы идут по DoH через Главный узел (`DOH_MAIN`: `https://1.1.1.1/dns-query#v2s-main`, `https://8.8.8.8/dns-query#v2s-main`).
  - Уже разрешённые хостом IPv4-адреса прямых серверов (`direct_hosts`) помещаются в корневую секцию `hosts` конфига `mihomo` — ответ мгновенно возвращается из памяти без выхода в сеть (критично при активном `StrictFirewall LeakGuard`).
  - Домены прямых серверов без известных IP (`direct_domains`) получают `nameserver-policy` `+.domain` через `DOH_DIRECT` (`#v2s-direct`).
- **Отказоустойчивая группа `v2s-main` (`SystemTunSpec.fallback_ports`):**
  - При пустом `fallback_ports` (`[]`, по умолчанию) `v2s-main` остаётся одиночным прокси `socks5` на `127.0.0.1:<socks_port>` без секции `proxy-groups` (полная обратная совместимость).
  - Когда `VlessApp._system_tun_spec()` передаёт живые резервные порты (`fallback_ports`, до `SYSTEM_TUN_MAX_FALLBACK_PORTS = 3` портов из включённых резервных цепочек `Р1`/`Р2` без `through_main` и второго Главного узла, исключая `active_port`), `build_config()` создаёт прокси `v2s-main-primary` (`socks_port`) и `v2s-main-fb-1..N` (`fallback_ports`), а поверх них — `proxy-group` `v2s-main` типа `fallback` (`url: "http://www.gstatic.com/generate_204"`, `interval: 10`, `timeout: 3000`, `lazy: false`). И пользовательский трафик (`MATCH,v2s-main`), и DoH DNS (`https://1.1.1.1/dns-query#v2s-main`, `https://8.8.8.8/dns-query#v2s-main`) автоматически переключаются на резервный порт во время рестарта основного Главного узла без ошибок `connectex: actively refused`.
- **Горячий `reload()` без UAC и дебаунс `hosts`-обновлений:** при смене `fallback_ports`, правил приложений (`app_rules`), `direct_programs` или списка прямых серверов обновлённый конфиг отправляется работающему привилегированному `mihomo` по `PUT http://127.0.0.1:<controller_port>/configs?force=true` со случайным секретом (`controller_secret`), без перезапуска PowerShell-хелпера и без повторного окна UAC. Изменения `fallback_ports`, `app_rules` и `direct_programs` применяются немедленно, тогда как частые обновления **только** секции `direct_hosts` (`hosts`) ограничиваются окном `RELOAD_HOSTS_COOLDOWN_S = 15.0 с` (с пропуском идентичных JSON-конфигов), чтобы не сбрасывать активный сниффер и DoH-сессии `mihomo`.
- **Флаг раздачи (Tethering / Hotspot):** настройка `allow_tethering` (`amneziawg.py` / `settings_manager.py`) управляет разрешением транзитного трафика подключённых устройств локальной сети / мобильного хотспота.

### 1.2. Двойной Главный узел и управляемые режимы (`chains_model.py`, `settings_manager.py`)
Система поддерживает два независимых слота Главного узла:
- **Слот 1 (`service: "system_tun"`, `Главный узел`):** порт по умолчанию `1888` (`HTTP 11888`).
- **Слот 2 (`service: "system_tun_2"`, `Главный узел 2`, включается `main2_enabled: true`):** порт по умолчанию `1889` (`HTTP 11889`).
- **Разделение потребителей (`tun_slot` и `chains_slot`):**
  - `tun_main_slot()` / `tun_main_port()` / `tun_main_chain()` определяют, какой из двух Главных узлов питает системный адаптер `v2s-system`.
  - `chains_main_slot()` / `chains_main_port()` / `chains_main_chain()` определяют, какой Главный узел обслуживает цепочки (`Through Главный TUN`, `parallel_main` / `via-main` и несущую `@main`). Это позволяет держать системный трафик ОС на одном Главном узле (`:1888`), а рабочие цепочки и профили — на втором (`:1889`) без взаимной конкуренции за канал.
- **Управляемые топологии каждого слота (`MAIN_MODES`):**
  1. `dual_awg` (**по умолчанию**, «Через резервные узлы (2×AWG)», алиасы `via_reserve`, `via_reserves`, `reserve_dual_awg`, `triple_awg`) — 3-уровневая схема: `hop 0 = @reserve ∥ @reserve2` (`default_reserve_carriers`, с авто-включением `parallel_nodes = true` и `reserve2.enabled = true` через `ensure_main_reserves()`) → `hop 1 = 2×AWG` (`reserve: true`, приватные копии AmneziaWG через `UdpBridgeMux` / `PrivateAWG`), с последующей ресинхронизацией резервов `apply_reserve_mode()` во избежание пересечения AWG-ключей.
  2. `manual` (`Ручной`) — произвольная пользовательская конфигурация звеньев и сабцепочек.
  3. `triple_vless_awg` (`3×VLESS → AWG`) — `3` параллельных входа VLESS (из `entry_sets` / набора прямых `Главный узел - прямые`) → `1` приватный выход AmneziaWG (`exit_sets`) через `UdpBridgeMux`.
  4. `triple_awg_awg` (`3×AWG → AWG`) — `3` параллельных входа AmneziaWG → `1` выход AmneziaWG через `UdpBridgeMux`.
  5. `dual_awg_dual_awg` (`2×AWG → 2×AWG`) — `2` параллельных входа AmneziaWG → `2` выхода AmneziaWG (основной + резервная единица).

### 1.3. Защита от самоперехвата (Hairpin Storm) и обход TUN для Резервных узлов (`gui.py`, `chains_model.py`)
Для полного исключения рекурсивного попадания служебных прокси и фоновых проб обратно в `v2s-system` действуют три обязательных барьера:
1. **Явное правило `PROCESS-PATH` для `bin\xray-direct.exe` (`gui._system_tun_spec`):** все прямые узлы запускаются отдельным бинарником `bin\xray-direct.exe` (`config_builder.ensure_direct_xray()`, с `sendThrough` на IP физического интерфейса). Полный путь к `xray-direct.exe` обязательно включается в `SystemTunSpec.direct_programs`, формируя правило `PROCESS-PATH,<...>\bin\xray-direct.exe,v2s-direct` в `runtime/system-tun/config.yaml` (тогда как обычный `bin\xray.exe` остаётся туннелируемым для узлов, которые намеренно идут через TUN).
2. **Автоматическое включение прямых, резервных и донорских VLESS-узлов в прямой набор (`gui._system_tun_direct`, `chains_model.tun_direct_plan`) со строгой изоляцией мостовых выходов (`LeakGuard`):**
   - `chains_model.tun_direct_plan()` включает активные узлы (`_chain_sids`) включённых резервных цепочек (`@reserve` и `@reserve2`), кроме случаев, когда на резервной цепочке явно активирован `through_main: true` (`tun_bypass: false` без `parallel_main`).
   - `VlessApp._system_tun_compute_direct_sids()` дополняет прямой набор для `bin\xray-direct.exe` (`v2s-direct`) подтверждёнными VLESS-узлами из `Главный узел - прямые` (`direct_set_sids`), кандидатами пулов `hop 1` включённых резервных цепочек, входными VLESS-донорами (`hop 1`) активных цепочек без явного `through_main`, узлами группы мостов (`bridge: true`), узлами с собственным `tun_bypass: true` и активными оперативными донорами (`runtime/mods/chains/state.json` `donor` / `par["0"]` / `units`). Это исключает лавину `connectex: actively refused` через `:1888` при рестарте Главного узла.
   - При этом любые мостовые и зарезервированные выходные узлы (`on_bridge: true`, `chain_bridge`, активный `_bridge_port` / `bridgeVia`, целевой `node` служебной цепочки `on_bridge`, `exit_node`, `chain_reserve` / `hop_reserve`, несокетные звенья `hops[1:]` и входы цепочек с явным `through_main: true`) жёстко исключаются из `direct` и из `runtime/system_tun.json` `direct[]`, сохраняя инварианты `LeakGuard`.
3. **Троттлинг проб и подавление `SelfRecovery` для простаивающих туннельных узлов (`gui.py`):**
   - Кэшируемый по штампу `settings.json` набор `_active_chain_sids()` содержит только прокси, **реально задействованные сейчас** во включённых цепочках (`needed()`), исключая спящие кандидаты из пулов и наборов.
   - Метод `ProxyInstance._is_idle_tun_node()` возвращает `True`, если системный TUN активен, узел работает в режиме `"tunnel"` (не прямой) и не обслуживает ни один закреплённый профиль (`System_Proxy`, `Work_Proxy`, `Telegram_Proxy`), ни активный мост/выход `On-Bridge`, ни узел из `_active_chain_sids()`.
   - Для таких простаивающих узлов интервал фоновых проб увеличивается до **`TUN_IDLE_PROBE_INTERVAL_S = 180.0 с`** в облегчённом режиме (`deep = False`), а автоматические перезапуски живого процесса `SelfRecovery` подавляются, предотвращая шторм из десятков тысяч рекурсивных соединений через Главный узел при его деградации. Активные, закреплённые и прямые узлы сохраняют штатный опрос `10–20 с` и `SelfRecovery`.

### 1.4. Устойчивый автозапуск Системного TUN при холодном старте и смене сети (`system_tun.py`, `gui.py`)
При загрузке Windows или выходе из сна `vless2socks` часто стартует на 20–90 секунд раньше, чем Wi-Fi, Ethernet или USB-тетеринг получают IP и маршрут `0.0.0.0/0`. Без разделения причин отказа супервизор `_system_tun_supervise()` ошибочно сжигал лимит попыток `SYSTEM_TUN_START_TRIES = 2` ещё до показа UAC и навсегда блокировал запуск `v2s-system`, из-за чего цепочки после появления сети оживали сами, а браузеры и система оставались без VPN.

```mermaid
stateDiagram-v2
    [*] --> Stopped
    Stopped --> WaitingNet: start() = False & ERR_NO_EGRESS\n(нет Wi-Fi/Ethernet, UAC не вызывался;\ntries не растёт, лог 1 раз)
    WaitingNet --> WaitingNet: повтор каждые 15 с\n(SYSTEM_TUN_NO_NET_RETRY_S)
    WaitingNet --> Starting: появление/смена физ. IP\n(_system_tun_on_network_change)\nили повтор на 15 с -> egress найден
    Stopped --> Starting: egress найден -> ShellExecuteW(runas)
    Starting --> Running: mihomo поднял v2s-system\n(tries=0, waiting_net=False, blocked="")
    Starting --> BlockedUAC: 2 реальных сбоя подряд\n(отказ UAC / таймаут помощника)
    BlockedUAC --> BlockedUAC: смена сети НЕ спамит UAC
    BlockedUAC --> Starting: system_tun_retry() /\nсмена настроек / тумблер тетеринга
```

| Класс сбоя `system_tun.start()` | `error_code` / признак | Показывался ли UAC | Влияние на `SYSTEM_TUN_START_TRIES` | Интервал повтора и пробуждение |
| --- | --- | --- | --- | --- |
| **Временное отсутствие физического адаптера** (старт ОС, переподключение Wi-Fi, оффлайн) | `ERR_NO_EGRESS` (`"no_egress"`) / префикс `NO_EGRESS_ERROR_PREFIX` (`is_no_egress_error(st) == True`) | **Нет** (отказ до `ShellExecuteW(..., "runas", ...)`) | **Не инкрементируется (`tries` не растёт, `_system_tun_start_blocked` не ставится)** | `SYSTEM_TUN_NO_NET_RETRY_S = 15.0 с` + **мгновенное пробуждение** через `_system_tun_on_network_change()` при появлении/смене физического IP (`_check_network_route`) или `direct_probe` (`reason == "network"`) с инвалидацией кэша `amneziawg.invalidate_interface_cache()`; сообщение `ожидание сети` пишется в лог хоста **один раз** за эпизод |
| **Реальный сбой запуска** (отказ UAC `rc == 5`, таймаут `START_WAIT = 30 с`, ошибка конфига/mihomo) | `""` (`is_no_egress_error(st) == False`) | **Да** (или критическая ошибка конфигурации) | Инкрементирует `_system_tun_tries`; при `>= SYSTEM_TUN_START_TRIES` (`2`) ставит `_system_tun_start_blocked` | `SYSTEM_TUN_RETRY_S = 60.0 с` до блокировки; после блокировки смена сети **НЕ** снимает замок (исключает спам UAC); разблокируется только вручную (`system_tun_retry()`), сменой настроек TUN или переключением `tun_allow_tethering_adapters` |

При каждом вызове `_system_tun_on_network_change()` (смена физического IP адаптера или обнаружение новой сети в `direct_probe`) хост также:
- атомарно записывает текущий UNIX-штамп (`float`) в `runtime/mods/chains/net_changed.ts` (создавая родительские каталоги и молча перехватывая ошибки ввода-вывода), чтобы `chains_watcher` немедленно сбросил backoff и в первую очередь восстановил Главный и Резервные узлы;
- немедленно запускает проверку маршрута по событию `NotifyAddrChange` / `NotifyRouteChange` (`after(0, _check_network_route)`), сбрасывает паузу ребинда (`_system_tun_restart_at`) для прямых и донорских прокси Главного/Резервных узлов и ставит их первыми в очередь опроса и перезапуска (`_system_tun_prioritize_instances` в `restart_proxies_throttled`, `_start_status_sweep` и `_system_tun_probe_tick`) впереди десятков второстепенных прокси.

---

## Requirements

### Requirement: Standard `TUN_MTU = 1500` & Explicit `xray-direct.exe` Process Bypass in `v2s-system`
Конфигурация `v2s-system` (`system_tun.build_config`) MUST выставлять `tun.mtu = 1500`, исключать `LAN_NETS` и добавлять правило `PROCESS-PATH,<path>,v2s-direct` для полного пути `bin\xray-direct.exe`, передаваемого из `VlessApp._system_tun_spec()`.

#### Scenario: Генерация `runtime/system-tun/config.yaml` при запуске системного TUN
- **GIVEN** системный TUN включён и направляет трафик в Главный узел `:1888`
- **WHEN** `VlessApp._system_tun_spec()` формирует `SystemTunSpec` и вызывается `system_tun.build_config(spec)`
- **THEN** `cfg["tun"]["mtu"] == 1500`, а в `cfg["rules"]` перед `MATCH,v2s-main` присутствует правило `PROCESS-PATH,<APP_DIR>\bin\xray-direct.exe,v2s-direct`

---

### Requirement: Dual Main Node Slot Separation (`tun_slot` vs `chains_slot`) & Managed Modes
Система SHALL поддерживать два слота Главного узла (`system_tun` на `:1888` и `system_tun_2` на `:1889`) с независимым выбором слота для системного адаптера (`tun_slot` → `tun_main_port()`) и для подсистемы цепочек (`chains_slot` → `chains_main_port()`), а также 5 режимов каждого слота: **`dual_awg` по умолчанию («Через резервные узлы (2×AWG)»)**, `manual`, `triple_vless_awg`, `triple_awg_awg` и `dual_awg_dual_awg`.

#### Scenario: Независимое разведение системного TUN и цепочек по двум Главным узлам
- **GIVEN** `main2_enabled = true`, `tun_slot = 1` (`port = 1888`), `chains_slot = 2` (`port2 = 1889`)
- **WHEN** запрашиваются `tun_main_port()` и `chains_main_port()`
- **THEN** `v2s-system` направляет системный трафик в `127.0.0.1:1888`, а все цепочки с `Through Главный TUN` / `parallel_main` / `@main` направляются в `127.0.0.1:1889`

---

### Requirement: Default `dual_awg` («Через резервные узлы (2×AWG)») Mode & Auto-Enabled Reserve Carriers (`ensure_main_reserves`)
1. Режимом по умолчанию Главного узла 1 и Главного узла 2 (`DEFAULT_MAIN_MODE`) MUST быть `dual_awg` («Через резервные узлы (2×AWG)», с нормализацией алиасов `via_reserve`, `via_reserves`, `reserve_dual_awg`, `triple_awg` → `dual_awg`).
2. При включении или применении режима `dual_awg` (`host_web/settings.py:system_tun_set`, `gui.py:_system_tun_tick`, `chains_model.ensure_main_reserves`) система MUST автоматически включать `parallel_nodes = true` и `reserve2.enabled = true`, создавать `@reserve` и `@reserve2` в режиме по умолчанию `triple_vless_plus_awg` (`3×VLESS + AWG`, `tun_bypass = true`), строить Главный узел как `hop 0 = @reserve ∥ @reserve2` → `hop 1 = 2×AWG` (`reserve = true`) и пересинхронизировать резервные цепочки (`apply_reserve_mode`) после Главных узлов, исключая коллизии AWG-ключей.
3. В `_build_mode_info()` (`entries` = резервы-несущие, `exits` = `2×AWG`) и WebUI (`MainTunModeBlock.tsx`, `ChainGraph.tsx`, `texts.ts`) режим `dual_awg` MUST отображаться как «Через резервные узлы (2×AWG)» с меткой `резерв-вход` на входе и отдельными бейджами параллельного режима резервов на графе цепочки.

#### Scenario: Включение Главного узла в режиме по умолчанию `dual_awg` при ранее выключенных резервах
- **GIVEN** `parallel_nodes = false`, `reserve2.enabled = false`, в пуле есть VLESS и >= 2 узла AWG
- **WHEN** пользователь включает Главный узел (или переводит его в `dual_awg`) через `POST /api/main/settings/system-tun` либо тик `_system_tun_tick`
- **THEN** `ensure_main_reserves()` автоматически включает `parallel_nodes = true` и `reserve2.enabled = true`, создаёт `@reserve` и `@reserve2` (`triple_vless_plus_awg`, `tun_bypass = true`), Главный узел получает `hop 0: @reserve ∥ @reserve2` → `hop 1: 2×AWG` (`reserve = true`), а резервные цепочки не забирают зарезервированные Главным узлом AWG-ключи

---

### Requirement: Automatic Direct TUN Bypass for Enabled Reserve Chains in `tun_direct_plan`
`chains_model.tun_direct_plan()` MUST автоматически включать активные узлы (`_chain_sids`) включённых резервных цепочек (`@reserve` и `@reserve2`) в набор прямого обхода `v2s-system`, кроме случаев, когда на резервной цепочке явно активирован `through_main: true` (`tun_bypass: false` и не `parallel_main`).

#### Scenario: Защита `@reserve` и `@reserve2` от петли через системный TUN
- **GIVEN** системный TUN включён, включены `@reserve` (`parallel_nodes = true`) и `@reserve2` (`reserve2.enabled = true`), и ни у одной из них не выставлен `through_main = true`
- **WHEN** вычисляется `chains_model.tun_direct_plan(data, nodes)`
- **THEN** активные входные узлы и мосты единиц обеих резервных цепочек попадают в план прямого выхода (`xray-direct.exe` + `sendThrough`), не уходя внутрь `v2s-system`

---

### Requirement: 180s Probe Throttling & `SelfRecovery` Suppression for Idle TUN-Routed Nodes
Пока `v2s-system` активен, любой запущенный прокси-инстанс в режиме `SYSTEM_TUN_TUNNEL`, для которого `_is_idle_tun_node() == True` (не закреплён за `System_Proxy` / `Work_Proxy` / `Telegram_Proxy`, не является мостом/`On-Bridge` и не входит в `_active_chain_sids()`), MUST опрашиваться не чаще раза в `180.0 с` (`TUN_IDLE_PROBE_INTERVAL_S`, `deep=False`) и НЕ перезапускаться механизмом `SelfRecovery` при сбое апстрима.

#### Scenario: Падение Главного узла при 100+ запущенных второстепенных прокси
- **GIVEN** `v2s-system` включён, в программе запущено 120 обычных прокси вне активных цепочек и 5 закреплённых `System_Proxy` / активных хопов цепочек
- **WHEN** Главный узел временно теряет связность
- **THEN** 120 простаивающих узлов опрашиваются раз в `180 с` без глубоких проб и не уходят в каскадные рестарты `SelfRecovery`, тогда как активные хопы цепочек и `System_Proxy` сохраняют быстрый мониторинг и самовосстановление

---

### Requirement: Non-Blocking No-Egress Wait & Automatic Network-Arrival Wakeup for System TUN
1. `SystemTunManager.start()` при отсутствии физического интерфейса выхода (`physical_interface(force=True) == ""`) MUST возвращать `False` с `error_code = ERR_NO_EGRESS` (`"no_egress"`), `is_no_egress_error(status()) == True`, до вызова `ShellExecuteW(..., "runas", ...)`, и сбрасывать `error_code` в `""` при успешном запуске или любом ином сбое.
2. `VlessApp._system_tun_supervise()` при `not ok and _system_tun_is_no_egress(mod, st)` MUST **НЕ** увеличивать `_system_tun_tries` и **НЕ** выставлять `_system_tun_start_blocked`: вместо этого переходить в состояние ожидания сети (`_system_tun_waiting_net = True`), логировать ожидание один раз за эпизод и перепроверять каждые `SYSTEM_TUN_NO_NET_RETRY_S` (`15.0 с`).
3. При появлении или смене физического IP (`_check_network_route`) либо смене сети в `direct_probe` (`reason == "network"`) `VlessApp._system_tun_on_network_change()` MUST инвалидировать кэш адаптеров (`amneziawg.invalidate_interface_cache()`) и немедленно пробуждать ожидающий `v2s-system` (`_system_tun_check_at = -1e9`), но MUST **НЕ** снимать блокировку `_system_tun_start_blocked`, выставленную после реальных отказов UAC.

#### Scenario: Холодный старт Windows до подключения Wi-Fi и последующее появление сети
- **GIVEN** `system_tun.enabled = true`, `vless2socks` стартует из автозагрузки, когда Wi-Fi ещё отключён (`physical_interface() == ""`)
- **WHEN** супервизор `_system_tun_supervise()` выполняет 5 последовательных проверок с интервалом `15 с`, а затем Wi-Fi подключается и получает IP `10.87.42.181`
- **THEN** на всех 5 проверках `_system_tun_tries == 0`, `_system_tun_start_blocked == ""`, сообщение `ожидание сети` записано в лог ровно 1 раз, UAC не запрашивался; сразу при появлении `10.87.42.181` вызывается `_system_tun_on_network_change()`, кэш адаптеров сбрасывается и на следующем тике `v2s-system` автоматически запускается

#### Scenario: Сохранение антиспам-защиты UAC при реальном отклонении UAC
- **GIVEN** физический адаптер активен, и пользователь дважды отклоняет запрос UAC (`error_code == ""`)
- **WHEN** срабатывает `SYSTEM_TUN_START_TRIES = 2` и позже происходит смена Wi-Fi (`192.168.1.199 -> 10.87.42.181`)
- **THEN** `_system_tun_start_blocked` остаётся установленным, `_system_tun_on_network_change()` возвращает `False`, и повторное окно UAC не показывается до явного `system_tun_retry()` или изменения настроек TUN

---

### Requirement: Fallback `proxy-group` for `v2s-main` & Hosts-Only `reload()` Cooldown
1. `SystemTunSpec` SHALL принимать `fallback_ports: list[int] = []`. При пустом списке (или отсутствии валидных портов, отличных от `socks_port`) `system_tun.build_config()` MUST оставлять `v2s-main` одиночным прокси `socks5` на `127.0.0.1:<socks_port>` без секции `proxy-groups`.
2. При наличии валидных уникальных портов в `fallback_ports` (`!= socks_port`) `system_tun.build_config()` MUST создавать прокси `v2s-main-primary` (`socks_port`) и `v2s-main-fb-1..N` (`fallback_ports`), а также `proxy-group` `v2s-main` типа `fallback` (`proxies: ["v2s-main-primary", "v2s-main-fb-1", ...]`, `url: "http://www.gstatic.com/generate_204"`, `interval: 10`, `timeout: 3000`, `lazy: false`), через которую маршрутизируются и `MATCH,v2s-main`, и DoH `nameserver` (`#v2s-main`).
3. `VlessApp._system_tun_spec()` MUST собирать до `3` живых локальных портов из включённых резервных цепочек (`@reserve`, `@reserve2` без явного `through_main`) и второго Главного узла (`main2_enabled`, исключая `active_port`) и передавать их в `fallback_ports`.
4. `SystemTunManager.reload()` MUST поддерживать горячее обновление `fallback_ports` без UAC-перезапуска и подавлять повторные перезагрузки `mihomo` в течение `RELOAD_HOSTS_COOLDOWN_S = 15.0 с`, когда изменился **только** непустой раздел `direct_hosts` (`hosts`), но MUST применять изменения `fallback_ports`, `app_rules` и `direct_programs` немедленно.

#### Scenario: Бесшовное переключение трафика и DoH при рестарте основного порта `:1888`
- **GIVEN** системный TUN работает с `socks_port = 1888` и живыми резервными портами `fallback_ports = [1914, 1889]`
- **WHEN** вызывается `system_tun.build_config(spec)` (или горячий `reload(spec)`) и основной процесс цепочки на `:1888` кратковременно перезапускается
- **THEN** в конфиге `mihomo` присутствует `fallback`-группа `v2s-main` по `["v2s-main-primary", "v2s-main-fb-1", "v2s-main-fb-2"]`, а правило `MATCH,v2s-main` и DoH-резолверы `#v2s-main` уходят через живой резерв `:1914` без отказа соединений

#### Scenario: Подавление шторма горячих перезагрузок `mihomo` на мелких обновлениях `direct_hosts`
- **GIVEN** `SystemTunManager.reload()` только что обновил конфиг `mihomo` (`t = 100.0 с`)
- **WHEN** через `3 с` (`t = 103.0 с < 115.0 с`) поступает `reload()` только с обновлённым `direct_hosts`, а через `1 с` (`t = 104.0 с`) поступает `reload()` с новым `fallback_ports = [1914]`
- **THEN** первый `hosts`-only запрос откладывается без HTTP `PUT` к контроллеру `mihomo`, а второй запрос с изменённым `fallback_ports` немедленно отправляет новый конфиг в `mihomo`

---

### Requirement: Fast Network-Change Signal (`net_changed.ts`) & Main/Reserve Proxy Prioritization
1. `VlessApp._system_tun_on_network_change()` MUST атомарно записывать текущий UNIX-штамп (`float`) в `runtime/mods/chains/net_changed.ts` (создавая родительские каталоги и перехватывая любые ошибки ввода-вывода), сохраняя прежнее поведение пробуждения `ERR_NO_EGRESS` и защиту от повторного показа UAC при `_system_tun_start_blocked`.
2. При смене физической сети хост MUST сбрасывать паузу ребинда (`_system_tun_restart_at`) для прямых и донорских прокси Главного и Резервных узлов и ставить их в начало очереди перезапуска (`restart_proxies_throttled`), опроса здоровья и прямой пробы впереди остальных прокси.

#### Scenario: Переключение Wi-Fi при 35+ запущенных второстепенных прокси
- **GIVEN** запущены 35 обычных прокси и прямые/донорские узлы Главного и Резервного узлов (`M_HOP`, `R_HOP`, `D_DONOR`), физический IP меняется `192.168.1.10 -> 10.0.0.25`
- **WHEN** вызывается `_system_tun_on_network_change("192.168.1.10", "10.0.0.25")` и `restart_proxies_throttled()`
- **THEN** файл `runtime/mods/chains/net_changed.ts` содержит свежий `float`-штамп времени без остаточных `.tmp`-файлов, а `M_HOP`, `R_HOP` и `D_DONOR` перезапускаются в первой волне раньше всех 35 второстепенных прокси

---

### Requirement: Direct & Donor VLESS Bypass via `xray-direct.exe` with Strict LeakGuard Exit Exclusion
`VlessApp._system_tun_direct()` (и запись `runtime/system_tun.json` в `_system_tun_state()`) MUST включать в прямой набор (`bin\xray-direct.exe` / `v2s-direct`) проверенные VLESS-узлы из `Главный узел - прямые`, кандидатов `hop 1` включённых резервных цепочек, входных VLESS-доноров (`hop 1`) цепочек без явного `through_main`, активных оперативных доноров из `state.json`, VLESS-мосты (`bridge: true`) и узлы с `tun_bypass: true`, но MUST жёстко исключать любые мостовые и зарезервированные выходы (`on_bridge`, `chain_bridge`, `_bridge_port`, `bridgeVia`, целевой `node` цепочки `on_bridge`, `exit_node`, `chain_reserve` / `hop_reserve`, несокетные `hops[1:]` и входы цепочек с явным `through_main: true`).

#### Scenario: Защита донорских VLESS от петли через `:1888` без утечки мостовых выходов в `LeakGuard`
- **GIVEN** системный TUN включён на `:1888`, `V_HOP1_DONOR` служит входным мостом цепочки `On-Bridge · E_OB_SVC`, `V_MEM_DONOR` выдан оперативным донором Главному узлу в `state.json`, а `E_OB_SVC` и `E_ON_BRIDGE` являются мостовыми выходными узлами
- **WHEN** вычисляется `VlessApp._system_tun_direct()` и формируется `runtime/system_tun.json`
- **THEN** `V_HOP1_DONOR` и `V_MEM_DONOR` входят в `direct` (получают `bin\xray-direct.exe` + `sendThrough = "auto"` и разрешаются в `LeakGuard` `direct[]`), а `E_OB_SVC` и `E_ON_BRIDGE` отсутствуют и в `direct`, и в `LeakGuard` `direct[]`
