# Specification: System TUN (`v2s-system`), Dual Main Nodes & Hairpin Prevention (`system-tun-and-main-nodes`)

## Purpose

Описывает архитектуру системного туннеля Windows (`vless2socks/system_tun.py`, `gui.py`, `chains_model.py`, `settings_manager.py`): конфигурацию адаптера `v2s-system` на базе `mihomo` со стандартным **`TUN_MTU = 1500`**, беспетлевую маршрутизацию DNS (`redir-host`, `direct_hosts`, DoH), горячее обновление правил без повторного UAC, архитектуру **Двойного Главного узла** (`Главный узел` слот 1 `:1888` и `Главный узел 2` слот 2 `:1889` с управляемыми режимами `3×VLESS → AWG`, `3×AWG → AWG`, `2×AWG → 2×AWG`), а также комплексную защиту от самоперехвата (hairpin storm) и рекурсивных петель через `v2s-system`.

---

## 1. Architecture & Routing Model

```mermaid
flowchart TD
    OS["Весь IPv4 трафик Windows\n(0.0.0.0/1 + 128.0.0.0/1)"] --> TUN["Адаптер v2s-system (mihomo)\nTUN_MTU = 1500, redir-host DNS\n198.19.0.1/30"]
    TUN -- "1. LAN_NETS (IP-CIDR, no-resolve)" --> Direct["v2s-direct\n(interface-name: физ. адаптер)"]
    TUN -- "2. PROCESS-PATH: bin\\xray-direct.exe\n+ прямые AWG бинарники" --> Direct
    TUN -- "3. PROCESS-NAME (правила мода Приложения)" --> AppSocks["socks-<port> / fallback app-<grp>"]
    TUN -- "4. MATCH (всё остальное, killswitch)" --> MainSocks["v2s-main\nSOCKS5 127.0.0.1:<tun_main_port()>\n(:1888 слот 1 или :1889 слот 2)"]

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
- **Горячий `reload()` без UAC:** при смене порта Главного узла, правил приложений или списка прямых серверов обновлённый конфиг отправляется работающему привилегированному `mihomo` по `PUT http://127.0.0.1:<controller_port>/configs?force=true` со случайным секретом (`controller_secret`), без перезапуска PowerShell-хелпера и без повторного окна UAC.
- **Флаг раздачи (Tethering / Hotspot):** настройка `allow_tethering` (`amneziawg.py` / `settings_manager.py`) управляет разрешением транзитного трафика подключённых устройств локальной сети / мобильного хотспота.

### 1.2. Двойной Главный узел и управляемые режимы (`chains_model.py`, `settings_manager.py`)
Система поддерживает два независимых слота Главного узла:
- **Слот 1 (`service: "system_tun"`, `Главный узел`):** порт по умолчанию `1888` (`HTTP 11888`).
- **Слот 2 (`service: "system_tun_2"`, `Главный узел 2`, включается `main2_enabled: true`):** порт по умолчанию `1889` (`HTTP 11889`).
- **Разделение потребителей (`tun_slot` и `chains_slot`):**
  - `tun_main_slot()` / `tun_main_port()` / `tun_main_chain()` определяют, какой из двух Главных узлов питает системный адаптер `v2s-system`.
  - `chains_main_slot()` / `chains_main_port()` / `chains_main_chain()` определяют, какой Главный узел обслуживает цепочки (`Through Главный TUN`, `parallel_main` / `via-main` и несущую `@main`). Это позволяет держать системный трафик ОС на одном Главном узле (`:1888`), а рабочие цепочки и профили — на втором (`:1889`) без взаимной конкуренции за канал.
- **Управляемые топологии каждого слота (`MAIN_MODES`):**
  1. `manual` (`Ручной`) — произвольная пользовательская конфигурация звеньев и сабцепочек.
  2. `triple_vless_awg` (`3×VLESS → AWG`) — `3` параллельных входа VLESS (из `entry_sets` / набора прямых `Главный узел - прямые`) → `1` приватный выход AmneziaWG (`exit_sets`) через `UdpBridgeMux`.
  3. `triple_awg_awg` (`3×AWG → AWG`) — `3` параллельных входа AmneziaWG → `1` выход AmneziaWG через `UdpBridgeMux`.
  4. `dual_awg_dual_awg` (`2×AWG → 2×AWG`) — `2` параллельных входа AmneziaWG → `2` выхода AmneziaWG (основной + резервная единица).

### 1.3. Защита от самоперехвата (Hairpin Storm) и обход TUN для Резервных узлов (`gui.py`, `chains_model.py`)
Для полного исключения рекурсивного попадания служебных прокси и фоновых проб обратно в `v2s-system` действуют три обязательных барьера:
1. **Явное правило `PROCESS-PATH` для `bin\xray-direct.exe` (`gui._system_tun_spec`):** все прямые узлы запускаются отдельным бинарником `bin\xray-direct.exe` (`config_builder.ensure_direct_xray()`, с `sendThrough` на IP физического интерфейса). Полный путь к `xray-direct.exe` обязательно включается в `SystemTunSpec.direct_programs`, формируя правило `PROCESS-PATH,<...>\bin\xray-direct.exe,v2s-direct` в `runtime/system-tun/config.yaml` (тогда как обычный `bin\xray.exe` остаётся туннелируемым для узлов, которые намеренно идут через TUN).
2. **Автоматическое включение Резервных цепочек в `tun_direct_plan` (`chains_model.py`):** пока системный TUN включён, `tun_direct_plan()` автоматически включает активные прокси (`_chain_sids`: Hop-1 VLESS, параллельные входы и мосты единиц) всех включённых резервных цепочек (`@reserve` при `parallel_nodes == True` и `@reserve2` при `reserve2.enabled == True`) в план прямого выхода мимо TUN — **за исключением** случая, когда на самой резервной цепочке явно включён режим `through_main: true` (`tun_bypass: false` без `parallel_main`). Это гарантирует, что `@reserve` и `@reserve2` никогда не зацикливаются через упавший `v2s-system`.
3. **Троттлинг проб и подавление `SelfRecovery` для простаивающих туннельных узлов (`gui.py`):**
   - Кэшируемый по штампу `settings.json` набор `_active_chain_sids()` содержит только прокси, **реально задействованные сейчас** во включённых цепочках (`needed()`), исключая спящие кандидаты из пулов и наборов.
   - Метод `ProxyInstance._is_idle_tun_node()` возвращает `True`, если системный TUN активен, узел работает в режиме `"tunnel"` (не прямой) и не обслуживает ни один закреплённый профиль (`System_Proxy`, `Work_Proxy`, `Telegram_Proxy`), ни активный мост/выход `On-Bridge`, ни узел из `_active_chain_sids()`.
   - Для таких простаивающих узлов интервал фоновых проб увеличивается до **`TUN_IDLE_PROBE_INTERVAL_S = 180.0 с`** в облегчённом режиме (`deep = False`), а автоматические перезапуски живого процесса `SelfRecovery` подавляются, предотвращая шторм из десятков тысяч рекурсивных соединений через Главный узел при его деградации. Активные, закреплённые и прямые узлы сохраняют штатный опрос `10–20 с` и `SelfRecovery`.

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
Система SHALL поддерживать два слота Главного узла (`system_tun` на `:1888` и `system_tun_2` на `:1889`) с независимым выбором слота для системного адаптера (`tun_slot` → `tun_main_port()`) и для подсистемы цепочек (`chains_slot` → `chains_main_port()`), а также 4 режима каждого слота (`manual`, `triple_vless_awg`, `triple_awg_awg`, `dual_awg_dual_awg`).

#### Scenario: Независимое разведение системного TUN и цепочек по двум Главным узлам
- **GIVEN** `main2_enabled = true`, `tun_slot = 1` (`port = 1888`), `chains_slot = 2` (`port2 = 1889`)
- **WHEN** запрашиваются `tun_main_port()` и `chains_main_port()`
- **THEN** `v2s-system` направляет системный трафик в `127.0.0.1:1888`, а все цепочки с `Through Главный TUN` / `parallel_main` / `@main` направляются в `127.0.0.1:1889`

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
