# Specification: Multi-Hop Chain Engine, `UdpBridgeMux` & Front Failover (`chains-and-udp-bridge-mux`)

## Purpose

Описывает архитектуру многопрыжковых прокси-цепочек `vless2socks` (`vless2socks/chain_runtime.py`, `vless2socks/chain_awg.py`, `vless2socks/chain_front.py`, `vless2socks/udp_bridge_mux.py`, `mods/chains/chains_units.py`, `mods/chains/chains_watcher.py`): сборку конфигураций Xray и приватных копий AmneziaWG (`PrivateAWG`), локальный высокопроизводительный UDP-мультиплексор **`UdpBridgeMux`**, антифрагментационный зажим MTU на вложенных туннелях, фронтовую схему отказоустойчивых единиц (`Chain Front` + `Units`) с приоритетной лестницей `bal-bridge → bal-bridge-fb`, изоляцию слота Главного узла для цепочек (`chains_main_port()`) и автоматический failover несущей у `bridgeless` цепочек `On-Bridge`.

---

## 1. Architecture & Data-Plane Topology

```mermaid
flowchart LR
    Client["Клиент / Приложение\nSOCKS5 :1900..1999\nHTTP :11900..11999"] --> Front["Chain Front (xray)\nbal-chain / bal-bridge\ngRPC API :api_port"]
    Node["Exit / On-Bridge Узел\n(dialerProxy -> bridge-in\n:2000..2099, замок 15.7)"] --> Front
    Front -- "bal-bridge (приоритет par-*)" --> Par["par-<uid> (Активный мост единицы)"]
    Front -- "fallbackTag: bal-bridge-fb\n(только при падении par-*)" --> ViaMain["via-main\n127.0.0.1:<chains_main_port()>"]
    Front --> Unit["Unit / Chain Xray\nhop1 -> hop2 -> ... -> hopN\n(WireGuard MTU <= 1280)"]
    Unit --> PrivAWG["PrivateAWG (mihomo AWG 1.0-3.1)\nChained MTU <= 1200 (padded/S4)\nили <= 1240 (plain)"]
    PrivAWG -- "Один долгоживущий\nSOCKS5 UDP ASSOCIATE" --> Mux["UdpBridgeMux\n4 MiB RCV/SNDBUF, Batch 64,\nSIO_UDP_CONNRESET=False,\n6.0s BH + Exp Failback"]
    Mux --> Hop1["Параллельные входы Hop 1\n[:port_primary, :port_rsv1, :port_rsv2]"]
```

### 1.1. Режимы построения звеньев (`chain_runtime.py`, `chain_awg.py`)
- **Звено 1 (`hop1`):** подключается через локальный SOCKS5-порт уже запущенного узла хоста (`socket:<port>`, любой протокол: VLESS, AmneziaWG, WireGuard, OpenVPN, SOCKS5) либо группу мода `apps`.
- **Звенья `2..N` (`hop<k>`):** для протоколов `vless`, `wireguard`, `socks5` строятся внутри `xray` цепочки с `streamSettings.sockopt.dialerProxy = "hop<k-1>"` и принудительным удалением `sendThrough`. Для `socket:<port>` трафик идёт в локальный сокет работающего узла с сохранением его собственного маршрута и ключа.
- **Режим узла (`node_hop` / `On-Bridge`):** если звено является занятым WireGuard/AmneziaWG-узлом хоста, цепочка открывает `bridge-in` (`2000–2099`) со строгим замком `15.7` (`_bridge_rules`: разрешён трафик только на `host:port` и разрешённые IP сервера этого узла, всё остальное уходит в `block`, без sniffing; исключение — split-tunnel WireGuard с `ANY_DEST`). Сам узел ходит через `bridge-in` и сохраняет свой сокет и сессию ключа.
- **Зарезервированные выходы `PrivateAWG` (`hop "reserve"`, `chain_awg.py`):** хост останавливает общий инстанс (`NODE_RESERVE`), а цепочка поднимает приватный процесс `mihomo` (`runtime/mods/chains/<cid>/awg-<hop>-<n>/`), удаляющий `config.yaml` сразу после открытия порта. При наличии `>= 2` параллельных входных портов (`via_ports`) `PrivateAWG` автоматически поднимает перед `mihomo` локальный `UdpBridgeMux`.
- **Многоуровневая проверка живости (`probe()`):** туннель считается живым только при прохождении кворума `PROBE_QUORUM = 2` из 3 независимых HTTP-целей (`gstatic 204`, `msftconnecttest`, `captive.apple.com`) **плюс** успешного TLS-рукопожатия хотя бы с одним реальным сайтом из `REAL_TARGETS` (`github.com`, `www.microsoft.com`, `www.wikipedia.org`), что исключает зависание на «полумёртвых» AWG-сессиях.
- **Проверка split-туннеля (`probe_split()` для `WorkProxy`, `chain_runtime.py`):** для WireGuard-узлов без `0.0.0.0/0` в `AllowedIPs` запрещено сканировать произвольные хосты `AllowedIPs` или порт `22` (`SPLIT_FORBIDDEN_PORTS = {22}`). Проба обращается только к явно закреплённым приватным IPv4-целям `SPLIT_DEFAULT_HOSTS = ("192.168.1.138", "192.168.1.110:8080")` (переопределяется в `settings.json` ключом `split_probe_targets`), покрытым `AllowedIPs` узла (иначе fail-closed `[]`), отправляя **`GET / HTTP/1.1`** с `Host` и `Connection: close` через `_split_hello()` (вместо `HEAD`, который внутренний nginx на `192.168.1.138:80` обрывает пустым `EOF`/`444`), читая ровно 1 байт и сразу сбрасывая сокет; при отказе последнего успешного хоста (`_split_good`) автоматически выполняется failover на следующий закреплённый хост.

### 1.2. Высокопроизводительный UDP-мультиплексор `UdpBridgeMux` (`vless2socks/udp_bridge_mux.py`)
`PrivateAWG` (`mihomo` userspace WireGuard) открывает ровно **одну** долгоживущую сессию `SOCKS5 UDP ASSOCIATE` к своему `dialer-proxy`. Без мультиплексора гибель или тихий DPI-blackhole первого входа навсегда оставляет `mihomo` в мёртвом канале до полного перезапуска цепочки. `UdpBridgeMux` решает это прозрачно и защищён от пиковых нагрузок на Windows:

| Параметр / Механизм | Значение / Реализация | Назначение |
| --- | --- | --- |
| `UDP_SOCKET_BUF_BYTES` | `4 * 1024 * 1024` (`4 МиБ`) | Размер `SO_RCVBUF` и `SO_SNDBUF` на `udp_cli` и `cur.udp_sock` (`_configure_udp_socket`) — предотвращает переполнение дефолтного 64 КБ буфера Windows при гигабитных/многомегабайтных всплесках TCP slow-start внутри WG |
| `SIO_UDP_CONNRESET` | `False` (`-1744830452`) | Отключает сброс UDP-сокета в Windows (`WSAECONNRESET 10054`) при получении ICMP Port Unreachable |
| Неблокирующий пакетный дренаж | `MAX_BATCH_PACKETS = 64` | Сокеты переводятся в `setblocking(False)`; за одно пробуждение `select()` вычитывается до `64` датаграмм подряд со сбросом счётчиков `batch_tx` / `batch_rx` / `batch_blocked` под `self._lock` один раз на пачку (вместо 3–4 захватов GIL на каждый пакет) |
| Выживание `UDP ASSOCIATE` при транзиентных `OSError` | `_is_fatal_udp_sock_error` / `_is_transient_upstream_udp_error` | Транзиентные ошибки сокета (`WSAEWOULDBLOCK 10035`, `WSAECONNRESET 10054`, `WSAENOBUFS 10055`, `WSAEMSGSIZE 10040`, `EAGAIN`, `ECONNREFUSED`) на `udp_cli.recvfrom`/`sendto` логируются с троттлингом `5 с` и **никогда не закрывают** управляющий `cli_tcp` сессии `mihomo`; транзиентные `10040`/`10055` на `cur.udp_sock` не вызывают ложный failover |
| Гарантированная очистка сокетов | `try ... finally` в `_handle_udp_associate` | Дескриптор `udp_cli` и апстрим-ассоциация `cur` гарантированно удаляются из `self._active_socks` и закрываются при выходе клиента |
| Замок назначения (`15.7`) | `allowed_dests` | Пропускаются только датаграммы к разрешённым `(host/IP, port)` сервера AWG; прочие пакеты отбрасываются (`udp_blocked`, fail-closed) |
| Детектор тихого blackhole | `DEFAULT_BLACKHOLE_TIMEOUT_S = 6.0`, `DEFAULT_BLACKHOLE_MIN_TX = 6` | Переключение входа при `>= 6` безответных исходящих WG-пакетах подряд в течение `>= 6.0 с` (с адаптивным потолком до `30.0 с`), исключая ложные переключения на буферблоате при скачивании крупных файлов |
| Экспоненциальный штраф failback (`failback_strikes`) | `DEFAULT_BAD_COOLDOWN_S = 30.0`, база `2.5 ** strikes`, потолок `300.0 с` | Make-before-break возврат на приоритетный вход проверяет `/generate_204`; если возвращённый вход снова уходит в UDP-blackhole в пределах проверочного окна (`max(4 * blackhole_timeout_s, bad_cooldown_s)`), счётчик `failback_strikes[idx]` растёт и увеличивает кулдаун по `30 * 2.5^strikes` (до `300 с`), полностью пресекая пинг-понг «TCP жив / UDP мёртв» |

### 1.3. Зажим MTU вложенных туннелей (`amneziawg.py`, `chain_runtime.py`, `xray/config_builder.py`)
Когда WireGuard или AmneziaWG работает поверх моста (`via` / `dialerProxy` внутри VLESS + TLS/Reality + SOCKS5 UDP), внешний оверхед плюс обфускация AWG v3 вызывают фрагментацию и PMTUD blackhole при стандартном MTU `1280–1420`:
- **Chained AmneziaWG с транспортным паддингом (`CHAINED_AWG_PADDED_MAX_MTU = 1200`):** если `via` непуст и включён любой из параметров транспортного паддинга (`S4 > 0`, ненулевой `ContentPaddingAddition`, либо `RandomTrailers = on/true/1` — `_has_transport_padding(server) == True`), `_effective_mtu()` зажимает MTU до **`<= 1200`**.
- **Chained AmneziaWG без транспортного паддинга (`CHAINED_AWG_MAX_MTU = 1240`):** если `via` непуст и транспортного паддинга нет, `_effective_mtu()` зажимает MTU до **`<= 1240`** (сохраняя явно заданный меньший MTU). Прямой запуск (`via == ""`) сохраняет дефолт `1280` и потолок `MAX_AWG_MTU = 1420`.
- **Chained Xray WireGuard (`chain_runtime._hop_outbound` и `config_builder.py`):** на звеньях `2..N` многопрыжковой цепочки и при `bridge_via` параметр `settings["mtu"]` для `WireGuardServer` зажимается до **`<= 1280`**.

### 1.4. Фронт цепочки, приоритетный `bal-bridge` и изоляция `chains_main_port()` (`chain_front.py`, `chains_units.py`)
- Цепочка с сабцепочками запускает публичный процесс `front` (`<cid>.front`) и внутренние процессы единиц (`<cid>.<uid>`). Смена активной единицы выполняется мгновенно через gRPC API (`xray api bo` для оверрайда балансировщика, `ado`/`rmo` для добавления и удаления единиц) без закрытия публичных портов.
- **Приоритетная лестница `bal-bridge → bal-bridge-fb` вместо `roundRobin` (`chain_front.py`):** в режиме «Главный ∥ мост» (`parallel` на мостовом фронте `bridge_port`) балансировщик `bal-bridge` **не делит** соединения 50/50 через `roundRobin` между собственным быстрым мостом единицы (`par-<uid>`) и системным Главным узлом (`via-main`), так как разброс потоков по путям с разным MTU/RTT и вызов `rmo("via-main")` рвали активные скачивания (например, на `:1313`). Вместо этого `bal-bridge` выбирает селектор `["par-"]` с `fallbackTag: "bal-bridge-fb"`, а loopback-балансировщик `bal-bridge-fb` выбирает `["via-main"]` с `fallbackTag: "block"` при общем `burstObservatory` по `["via-main", "par-"]`.
- **Точное следование слоту Главного узла для цепочек (`chains_units.py`):** методы `Units._main_port_of()` и `Units._par_state()` определяют активную цепочку и порт Главного узла через `chains_model.chains_main_chain(data)` и `chains_model.chains_main_port()` (а не жёстко зашитый `system_tun_port` слота 1 `:1888`), благодаря чему при `chains_slot = 2` фронтовые цепочки используют Главный узел 2 (`:1889`) и полностью изолированы от системного адаптера `v2s-system` (`:1888`).

### 1.5. Failover несущей для `bridgeless` цепочек `On-Bridge` (`mods/chains/chains_watcher.py`)
Служебные цепочки `On-Bridge` без собственного VLESS-моста (`is_bridgeless_onbridge(chain) == True`, например сокеты на несущей `@main` с резервами `@reserve` / `@reserve2`) могут столкнуться с ситуацией, когда несущая `@main` проходит поверхностную HTTP-пробу звена `0`, но не пропускает трафик выходного узла (`bad >= 1 and bad == ni_cur`, «выход не отвечает»):
- `Watcher._check` выполняет до `NODE_FAST_RESTART_MAX` быстрых перезапусков выходного узла (`_restart_exit_node` с кулдауном `NODE_FAST_RESTART_COOLDOWN_S`).
- Как только лимит быстрых перезапусков исчерпан (`_fn[cid] >= NODE_FAST_RESTART_MAX`) и выход всё ещё не отвечает, `_check` немедленно вызывает `self._failover_carrier(cid, chain, via, bad_for_exit=True)`, переключая memory-only оверрайд несущей (`_carrier_override[cid]`) с деградировавшего `@main` на первый живой резервный носитель (`@reserve` или `@reserve2`).
- Деградировавший носитель помечается в `_carrier_bad_until[(cid, cur_ref)] = now + BAD_BRIDGE_S` (`600 с`), и `_check_carrier_return()` удерживает цепочку на резерве до истечения этого карантина + `CARRIER_RETURN_S` устойчивого здоровья основного носителя, исключая 20-секундный цикл возврата на сломанный по UDP `@main`.

### 1.6. Корреляция сбоев `hop 1`, реакция на `net_changed.ts` и экспоненциальный backoff мёртвого выхода (`mods/chains/chains_watcher.py`)
- **Межцепочечная корреляция отказов `hop 1` (`HOP1_CORRELATED_FAIL_WINDOW_S = 30.0`, `HOP1_SHARED_FAIL_COOLDOWN_S = 90.0`):** `Watcher` отслеживает события сквозного отказа / `выход не отвечает` по реальному `sid` первого звена в скользящем окне `30.0 с`. Если `>= 2` различных цепочек на одном и том же `hop 1` падают в пределах окна (даже когда локальный TCP-порт `hop 1` формально отвечает), этот `sid` переводится в общий кулдаун/деприоритизацию на `90.0 с` (`reason=hop1_correlated_fail`), а затронутые цепочки с `auto` на первом звене немедленно выполняют `auto-pick` на альтернативный здоровый вход вместо повторного рестарта на тот же деградировавший `hop 1`.
- **Мгновенная реакция на физическую смену сети (`runtime/mods/chains/net_changed.ts`):** `Watcher` проверяет `mtime` и содержимое файла `net_changed.ts` в `runtime/mods/chains/` в начале каждого шага и во время паузы цикла (`NET_CHANGED_POLL_S = 1.0 с`). При поступлении нового штампа времени немедленно сбрасываются retry-backoff таймеры Главного и Резервных узлов, очищаются серии dead-exit отказов, а цепочка Главного узла переносится в самое начало очереди шага с немедленным сохранением `state.json` сразу после её восстановления.
- **Экспоненциальный backoff при затяжном отказе выхода (`DEAD_CHAIN_FAST_CYCLES = 3`, `DEAD_CHAIN_RETRY_CAP_S = 600.0`):** для цепочек, не достигающих `ok=True` в последовательных циклах проверки, первые `3` цикла сохраняют быстрое восстановление (`NODE_RESTART` до `NODE_FAST_RESTART_MAX` и failover несущей), после чего включается экспоненциальный backoff `15 с → 30 с → 60 с → 120 с → 300 с → 600 с` (потолок `600.0 с`) с пропуском избыточных `NODE_RESTART` и перезапусков живого `xray`. Счётчик серии мгновенно сбрасывается при первом `ok=True`, ручном запуске/проверке/правке звеньев пользователем, восстановлении несущей или сигнале `net_changed.ts`.

### 1.7. Защита часов WireGuard / AmneziaWG (`wg_clock_guard.py`, `TAI64N` anti-replay), восстановление `On-Bridge` при смене сети и контроль сокетов (`chain_policy`, `ephemeral_guard`, `chains_units`)
В протоколах WireGuard и AmneziaWG каждое рукопожатие (`Noise_IKpsk2`) содержит зашифрованную UTC-метку `TAI64N`. Сервер хранит в памяти максимальный `TAI64N` каждого пира и молча отбрасывает пакеты с меньшим временем до наступления этого времени или перезапуска WG на сервере. Если системный UTC Windows прыгает вперёд (например, на `+8 ч` при расхождении аппаратных часов RTC и пояса Windows без `RealTimeIsUniversal = 1`), а затем откатывается службой `w32time`, пир оказывается заблокирован на сервере на часы.

| Компонент / константа | Значение / файл | Назначение |
| --- | --- | --- |
| `WgClockGuard` | `vless2socks/wg_clock_guard.py` | Потокобезопасный страж часов: детектор скачка `wall` vs `monotonic` (`JUMP_THRESHOLD_S = 30.0 с`), кворум реального UTC по HTTP `Date:` (`QUORUM_MIN_PROVIDERS = 2` независимых домена, согласие `<= 15.0 с`, `SAMPLE_TTL_S = 300.0 с`), хранение `max_sent_utc` по пирам в `runtime/wg_clock_guard.json` (без приватных ключей) |
| Пассивный сбор `Date:` | `vless2socks/socks_client.py` (`_http_exchange`) | Извлекает HTTP-заголовок `Date:` из каждого ответа существующих проб цепочек (`record_http_head`) без лишнего сетевого трафика; работает даже при блокировке NTP `UDP/123` |
| Pre-flight блок спешащих часов | `FUTURE_SKEW_BLOCK_S = 45.0 с` (`gui.py`, `chain_awg.py`, `chains_watcher.py`) | При `local_utc - real_utc > 45.0 с` (`clock_ahead`) или неподтверждённом скачке вперёд (`clock_unverified`) запуск `xray`/`mihomo` и `NODE_RESTART` **блокируются** до выравнивания UTC; `gui.py` инициирует `w32tm /resync /force` (троттлинг `60 с`) и ставит мягкий автоповтор через `15 с` (`_reconnect_timer_id`) без накрутки `node_backoff` |
| Диагностика отката `TAI64N` | `ROLLBACK_TOLERANCE_S = 5.0 с` (`chains_watcher.py`) | При `now_utc < max_sent_utc - 5.0 с` (`tai64n_rollback`) `Watcher._check` подавляет шторм `NODE_RESTART` и failover несущей, выводит в UI точное время разблокировки и проверяет выход мягко раз в `120 с`; при первом `ok=True` (рестарт WG на сервере) `note_peer_ok` немедленно сбрасывает `max_sent_utc` |
| Восстановление `On-Bridge` по `net_changed.ts` | `_poll_net_changed`, `_net_gen`, `_notify_dependents_on_carrier_up` (`chains_watcher.py`) | При смене Wi-Fi очищаются `_retry_at`, `_fails`, `_checked_at`, `_node_fast_n/_at`, `_carrier_bad_until` и для `bridgeless On-Bridge` цепочек (приоритет `Main → Reserve → On-Bridge`); инкремент `_net_gen` отменяет stale-повтор и backoff, если сеть сменилась посреди долгого шага; при подъёме `@main`/`@reserve`/`@reserve2` зависимые `On-Bridge` цепочки немедленно пробуждаются |
| Тайм-ауты сокетов и страж портов | `chain_runtime.chain_policy()`, `chain_front.py`, `ephemeral_guard.py` (`RUNAWAY_CULPRIT_PORTS = 3000`), `chains_units.BridgeClaims._sweep_lock` | Политика `connIdle = 45 с` (трафик) / `15 с` (пробы `userLevel: 1`), авто-рестарт одиночной цепочки-виновника уже на `warn` при `>= 3000` эфемерных портов, атомарный захват свободного пула под `_sweep_lock` без голодания `0/1` и защита `_warming()` от ложного прогрева после уже успешного `last_ok` |
| Рекомендация уровня ОС | `HKLM\...\TimeZoneInformation\RealTimeIsUniversal = 1` (DWORD) | Хранение RTC в UTC исключает сам скачок системных часов ±8 часов при расхождении локальной таймзоны Windows и аппаратных часов |

---

## Requirements

### Requirement: High-Throughput Non-Blocking `UdpBridgeMux` with Non-Fatal Transient `OSError` & Exponential Failback Backoff
`UdpBridgeMux` MUST настраивать локальные UDP-сокеты (`udp_cli` и `cur.udp_sock`) с буферами `SO_RCVBUF = SO_SNDBUF = 4 МиБ`, неблокирующим режимом и отключённым `SIO_UDP_CONNRESET` на Windows, дренировать до `64` пакетов за итерацию `select()` с одним сбросом счётчиков под локом, гарантированно освобождать `udp_cli` в `finally:` и **никогда не разрывать** клиентскую сессию `SOCKS5 UDP ASSOCIATE` (`cli_tcp`) при транзиентных ошибках UDP-сокета (`10035`, `10054`, `10055`, `10040`). При повторном UDP-blackhole после возврата на основной вход (`from_failback == True`) кулдаун этого входа MUST расти экспоненциально (`30.0 * 2.5 ** strikes`, до `300.0 с`).

#### Scenario: Передача многомегабайтного потока и транзиентный `WSAECONNRESET 10054` / `WSAENOBUFS 10055` без обрыва `PrivateAWG`
- **GIVEN** `PrivateAWG` (`mihomo`) подключён через `UdpBridgeMux` к параллельным входам `[:1121, :1122]`
- **WHEN** через туннель идёт скачивание `25+ МБ` с пачками по десятки WireGuard-датаграмм, либо ОС возвращает на `udp_cli` транзиентный `WSAECONNRESET (10054)` / `WSAENOBUFS (10055)` / `WSAEMSGSIZE (10040)`
- **THEN** `UdpBridgeMux` вычитывает пачки до `64` пакетов через 4-МиБ буферы без потери `cli_tcp`, сессия `UDP ASSOCIATE` остаётся живой, а при остановке мультиплексора `_active_socks` пуст

#### Scenario: Подавление пинг-понга при «TCP жив, UDP blackhole» на основном входе
- **GIVEN** основной вход `:1121` перестал пропускать UDP (при живом TCP `/generate_204`), и `UdpBridgeMux` через `6.0 с` (`>= 6` пакетов TX без RX) переключился на резерв `:1122`
- **WHEN** по истечении базового кулдауна `30 с` фоновая TCP-проба возвращает трафик на `:1121`, но `:1121` снова уходит в UDP-blackhole
- **THEN** `UdpBridgeMux` переключается обратно на `:1122`, инкрементирует `failback_strikes[0]` и назначает экспоненциально увеличенный кулдаун (`75 с`, затем `187.5 с`, до `300 с`), прекращая 10-секундный пинг-понг

---

### Requirement: Chained AmneziaWG & WireGuard Anti-Fragmentation MTU Clamping
При работе через локальный мост (`via` / `dialerProxy`) генераторы конфигураций MUST зажимать MTU вложенного туннеля:
1. В `amneziawg._effective_mtu(..., via=via)` при непустом `via`: до **`1200`**, если активен транспортный паддинг AWG (`S4 > 0`, `ContentPaddingAddition` или `RandomTrailers`), иначе до **`1240`**.
2. В `chain_runtime._hop_outbound()` для `WireGuardServer` на звеньях `2..N`: до **`1280`**.

#### Scenario: Сборка `mihomo`-конфига для AWG v3 с `S4=12`, `ContentPaddingAddition` и `RandomTrailers=on` поверх VLESS-моста
- **GIVEN** узел AmneziaWG v3 имеет в ссылке `mtu=1280`, `S4=12`, `ContentPaddingAddition=0-64`, `RandomTrailers=on` и запускается с `via="127.0.0.1:52100"`
- **WHEN** вызывается `build_mihomo_config(server, port, via="127.0.0.1:52100")`
- **THEN** поле `proxies[0]["mtu"]` устанавливается равным `1200` (а для AWG без `S4`/паддинга/трейлеров — `1240`, для прямого `via=""` — исходные `1280`)

---

### Requirement: Deterministic Priority Failover on Front `bal-bridge` & `chains_main_port()` Slot Isolation
1. В `chain_front.build_front_config(..., parallel=...)` мостовой балансировщик `bal-bridge` MUST направлять трафик приоритетно в собственный мост активной единицы (`selector: ["par-"]`) с `fallbackTag: "bal-bridge-fb"`, где `bal-bridge-fb` выбирает `["via-main"]` с `fallbackTag: "block"`, не разбрасывая соединения по `roundRobin` между `par-*` и `via-main`.
2. В `chains_units.py` (`_main_port_of` и `_par_state`) порт и цепочка Главного узла MUST определяться через `chains_model.chains_main_chain()` и `chains_model.chains_main_port()`, соблюдая настройку `chains_slot = 2`.

#### Scenario: Работа мостового фронта `:1313` при включённом `chains_slot = 2` (`:1889`)
- **GIVEN** системный TUN использует слот 1 (`:1888`), для цепочек выбран слот 2 (`chains_slot = 2`, порт `:1889`), и у сервисной цепочки `chain-14` активна единица `unit-3`
- **WHEN** строится конфигурация фронта `chain-14.front` в режиме `parallel`
- **THEN** `via-main` указывает на `127.0.0.1:1889` (не затрагивая `:1888`), все соединения по умолчанию идут через `par-unit-3`, и лишь при падении `par-unit-3` прозрачно уходят через `bal-bridge-fb` в `via-main`

---

### Requirement: Bridgeless On-Bridge Carrier Failover After Exhausted Fast Exit Restarts
Для `bridgeless` цепочки `On-Bridge` (`is_bridgeless_onbridge(chain) == True`) при отказе выходного звена (`bad >= 1 and bad == ni_cur`) и живом по HTTP носителе `Watcher._check` MUST после `NODE_FAST_RESTART_MAX` безуспешных быстрых рестартов выходного узла вызывать `_failover_carrier(cid, chain, via, bad_for_exit=True)`, переключая цепочку на живой `@reserve` / `@reserve2` и блокируя возврат на проблемный носитель на `BAD_BRIDGE_S` (`600 с`).

#### Scenario: Автоматический уход `WorkProxy` (`:1030`) со сломанного `@main` на `@reserve`
- **GIVEN** цепочка `chain-26` (`bridgeless On-Bridge`) идёт через `@main`, в резервах звена 0 указан живой `@reserve`, и выходной узел перестал отвечать через `@main`
- **WHEN** `NODE_FAST_RESTART_MAX` быстрых перезапусков выходного узла подряд не восстанавливают сквозную пробу цепочки
- **THEN** `Watcher` вызывает `_failover_carrier(..., bad_for_exit=True)`, переключает несущую на `@reserve`, сбрасывает счётчик быстрых рестартов и удерживает `_carrier_bad_until` на `600 с`, исключая преждевременный возврат на `@main`

---

### Requirement: Pinned HTTP/1.1 GET Split-Tunnel Probe with Automatic Fallback Host (`WorkProxy`)
`chain_runtime.probe_split()` MUST проверять split-tunnel WireGuard-узлы только по закреплённым приватным IPv4-целям (`SPLIT_DEFAULT_HOSTS = ("192.168.1.138", "192.168.1.110:8080")` или `settings.json["split_probe_targets"]`), покрытым `AllowedIPs` узла, никогда не обращаться к порту `22` (`SPLIT_FORBIDDEN_PORTS`), использовать `GET / HTTP/1.1` с `Host` и `Connection: close` (`_split_hello`) вместо `HEAD`, и автоматически переключаться на резервную цель при недоступности основной.

#### Scenario: Ответ nginx с обрывом `HEAD` и автоматический failover на `192.168.1.110:8080`
- **GIVEN** split-tunnel `WorkProxy` маршрутизирует `192.168.1.0/24`, на `192.168.1.138:80` сервер обрывает `HEAD` с `0` байт, но отвечает на `GET / HTTP/1.1` с `Host: 192.168.1.138`
- **WHEN** вызывается `probe_split()`, а затем `192.168.1.138:80` становится временно недоступен
- **THEN** первая проба проходит по `192.168.1.138:80` (`GET / HTTP/1.1`), а при его недоступности следующая проба автоматически переключается на `192.168.1.110:8080` (`Host: 192.168.1.110:8080`) и сохраняет туннель в состоянии `ok=True`

---

### Requirement: Cross-Chain Hop-1 Failure Correlation, `net_changed.ts` Priority Recovery & Dead-Exit Exponential Backoff
1. При сквозном отказе (`выход не отвечает` / e2e fail) `>= 2` различных цепочек, использующих один и тот же прокси `sid` на звене 1 в окне `HOP1_CORRELATED_FAIL_WINDOW_S = 30.0 с`, `Watcher` MUST помечать этот `sid` в общий кулдаун на `HOP1_SHARED_FAIL_COOLDOWN_S = 90.0 с`, деприоритизировать его при выборе `hop 1` и немедленно инициировать `auto-pick` на альтернативный живой вход для затронутых цепочек.
2. При обновлении `mtime`/содержимого `runtime/mods/chains/net_changed.ts` `Watcher` MUST немедленно очищать retry-backoff для Главного и Резервных узлов и выполнять проверку/восстановление Главного узла первым в порядке шага.
3. При последовательных неудачных циклах проверки без достижения `ok=True` `Watcher` MUST сохранять быстрое восстановление первые `3` цикла, а затем применять экспоненциальный backoff `15 с → 30 с → 60 с → 120 с → 300 с → 600 с` (с потолком `DEAD_CHAIN_RETRY_CAP_S = 600.0 с`), пропуская повторные `NODE_RESTART` до восстановления носителя/выхода (`ok=True`), ручного перезапуска/правки пользователем или сигнала `net_changed.ts`.

#### Scenario: Коррелированный отказ `Proxy-334` на двух цепочках и мгновенный уход на здоровый `hop 1`
- **GIVEN** `chain-22` и `chain-30` идут через `Proxy-334` на звене 1 (локальный порт `:1184` отвечает по TCP, но трафик до выходов оборван)
- **WHEN** `chain-22` и через `3 с` `chain-30` завершают проверку с `выход не отвечает`
- **THEN** `Proxy-334` получает кулдаун `90.0 с`, обе цепочки немедленно переключают звено 1 на альтернативные живые прокси пула без ожидания 30-секундного backoff, а новые переподборы обходят `Proxy-334` до истечения кулдауна

#### Scenario: Приоритетное восстановление Главного узла по сигналу `net_changed.ts` и подавление шторма `NODE_RESTART` на мёртвом выходе
- **GIVEN** Главный и Резервный узлы находятся в retry-backoff, а `chain-21` имеет постоянно недоступный выходной узел `Proxy-305`
- **WHEN** `chain-21` проходит более `3` неудачных циклов подряд, а затем физическая смена сети записывает новый штамп времени в `runtime/mods/chains/net_changed.ts`
- **THEN** до смены сети `chain-21` увеличивает интервал повтора по лестнице `15 → 30 → 60 → 120 → 300 → 600 с` без лишних `NODE_RESTART`, а после записи `net_changed.ts` серия и backoff Главного/Резервного узлов мгновенно сбрасываются и Главный узел проверяется первым в шаге

---

### Requirement: WireGuard / AmneziaWG Clock Guard (`TAI64N` Anti-Replay Protection)
1. `socks_client._http_exchange()` MUST пассивно передавать заголовок `Date:` из HTTP-ответов в `wg_clock_guard.record_http_head()`, формируя кворум реального UTC при согласии `>= 2` независимых провайдеров в пределах `QUORUM_AGREE_S = 15.0 с`.
2. Перед запуском любого WireGuard / AmneziaWG процесса (`gui.ProxyInstance.start()` / `start_async()`, `chain_awg.PrivateAWG.launch()`) и перед `Watcher._restart_exit_node()` MUST выполняться проверка `wg_clock_guard`:
   - Если локальный UTC опережает кворум реального UTC более чем на `FUTURE_SKEW_BLOCK_S = 45.0 с` (`clock_ahead`) либо зафиксирован живой скачок часов вперёд (`>= 30.0 с`) без подтверждённого кворума (`clock_unverified`), запуск/рестарт WG/AWG MUST быть заблокирован (ни один пакет с «будущим» `TAI64N` не отправляется на сервер), в `gui.py` без накрутки `node_backoff` планируется автоповтор через `15 с`, и инициируется троттленный `w32tm /resync /force`.
   - Максимальный отправленный `max_sent_utc` MUST сохраняться в `runtime/wg_clock_guard.json` без записи приватных ключей. При откате `now_utc < max_sent_utc - 5.0 с` (`tai64n_rollback`) `Watcher._check` MUST подавлять быстрые `NODE_RESTART` и failover несущей, выводить точный диагноз с временем разблокировки и проверять узел мягко раз в `120 с`, сбрасывая `max_sent_utc` при первом успешном `note_peer_ok()`.

#### Scenario: Блокировка запуска `WorkProxy` при скачке Windows на `+8 ч` и автостарт после синхронизации NTP
- **GIVEN** системные часы Windows спешат на `+8 ч` относительно реального UTC, а пробы `www.gstatic.com` и `cp.cloudflare.com` вернули HTTP `Date:` с реальным UTC
- **WHEN** `gui.ProxyInstance.start_async()`, `PrivateAWG.launch()` или `Watcher._restart_exit_node()` пытаются запустить WireGuard/AmneziaWG узел
- **THEN** `WgClockGuard` возвращает `allowed=False, reason="clock_ahead"`, процесс `xray`/`mihomo` не запускается, `max_sent_utc` не отравляется, `w32tm /resync /force` вызывается с кулдауном `60 с`, а после возврата системного времени к реальному UTC узел автоматически стартует на ближайшем 15-секундном тике

#### Scenario: Диагностика отката часов назад (`tai64n_rollback`) и мгновенный сброс после перезапуска WG-сервера
- **GIVEN** в `runtime/wg_clock_guard.json` для `Proxy-7` сохранён `max_sent_utc = T + 3 ч`, системные часы откатились на `T`, и `chain-26` получает `выход не отвечает`
- **WHEN** `Watcher._check` проверяет `chain-26`, а позже сервер WG перезапускают и следующая проба проходит (`ok=True`)
- **THEN** во время отката `Watcher` не вызывает `host.node_restart`, пишет в `error` точную причину `TAI64N` и ставит мягкую задержку `120 с`; как только проба возвращает `ok=True`, `note_peer_ok()` сбрасывает `max_sent_utc` до текущего времени

---

### Requirement: On-Bridge Network-Change Recovery (`_poll_net_changed`, `_net_gen` & Carrier Wake)
1. При поступлении нового `runtime/mods/chains/net_changed.ts` метод `Watcher._poll_net_changed()` MUST инкрементировать поколение сети `_net_gen`, сбрасывать `_retry_at`, `_fails`, `_checked_at`, `_node_fast_n`, `_node_fast_at` и `_carrier_bad_until` не только для `Main/Reserve`, но и для всех `bridgeless On-Bridge` цепочек (сохраняя порядок исполнения `Main → Reserve → On-Bridge`).
2. Если `_net_gen` изменился во время выполнения `Watcher._check` (смена Wi-Fi посреди долгого шага), `_check` MUST не выполнять stale `NODE_RESTART`, не увеличивать `_dead_exit_streak` и не ставить цепочку в retry-backoff, а немедленно вернуть её в `_force` и вызвать `wake()`.
3. При выходе несущей (`@main` / `@reserve` / `@reserve2`) в `ok=True` после сбоя или перезапуска `Watcher._notify_dependents_on_carrier_up()` MUST пробуждать зависимые `bridgeless On-Bridge` цепочки (сбрасывая их задержки и счётчики быстрых рестартов), чтобы немедленно обновить протухший SOCKS5 UDP-сокет выходного WireGuard/AmneziaWG узла.

#### Scenario: Смена Wi-Fi во время занятого шага `chain-26` (`WorkProxy`) и мгновенное пробуждение после подъёма `@main`
- **GIVEN** `chain-26` (`bridgeless On-Bridge` на `@main`) выполняет долгую пробу на старом Wi-Fi, и в этот момент приходит новый `net_changed.ts`
- **WHEN** `_poll_net_changed` увеличивает `_net_gen`, старый шаг `chain-26` завершается с отказом, а затем `chain-38` (`@main`) поднимается в `ok=True`
- **THEN** старый шаг `chain-26` не делает `NODE_RESTART` на старой сети и не уходит в backoff, а подъём `chain-38` немедленно пробуждает `chain-26` (`_force` + сброс `_retry_at` и `_node_fast_n`) для чистого переподключения на новой сети

---

### Requirement: Chain Socket Idle Policy, Runaway Ephemeral Port Guard & Atomic Pool Sweep
1. `chain_runtime.build_chain_config()` и `chain_front.build_front_config()` MUST включать `policy` (`connIdle = 45 с` на уровне `0`, `15 с` на уровне `1` для пробных inbound-ов `probe-*`, `cand-*`, `par-*`).
2. `ephemeral_guard` MUST распознавать одиночную цепочку-виновника (`RUNAWAY_CULPRIT_PORTS = 3000`) и инициировать её точечный рестарт через `chains_console._ephemeral_pressure()` уже на уровне `warn`/`act`, не дожидаясь исчерпания всего 16k пула.
3. `chains_units.BridgeClaims` MUST сериализовать расчёт свободного пула и резервирование кандидатов под `_sweep_lock` (освобождая всех неподходящих кандидатов до снятия лока), а `Units._warming()` MUST возвращать `True` только пока `last_ok is None`.
