# Дублирование пакетов через свой VPS (engarde + WireGuard)

Режим для конечного узла служебной On-Bridge цепочки. Каждый UDP-пакет WireGuard уходит на VPS сразу по двум путям;
доходит первая копия, вторая отбрасывается. Если один путь умер, пакеты уже шли по второму, поэтому переключение
мгновенное и без потерь.

```
xray узла: основной outbound --dialerProxy--> dup-wg (WireGuard, endpoint 127.0.0.1:51999)
udp_dup 127.0.0.1:51999 --+--> socks5 127.0.0.1:1888 (главный узел, System TUN) ----+--> VPS engarde-server :59401
                          +--> socks5 127.0.0.1:<bridge_port цепочки> (bridge-in) --+        |
                                                                                            v
                                                                    wg0 127.0.0.1:51820 --NAT--> сервер узла
```

* **udp_dup** (`python -m vless2socks.udp_dup`) работает на клиенте. Он шлёт копию каждого пакета через SOCKS5 UDP
  ASSOCIATE каждого пути, убирает дубли из ответов, сам переподключает упавший или замолчавший путь
  (backoff от 0.5 до 30 с; путь, который молчит 60 с, переподключается).
* **engarde-server** работает на VPS. Он принимает копии со всех адресов клиента и передаёт их в WireGuard (дубли
  входящих пакетов WireGuard отбрасывает сам, как replay). Ответ он отправляет по всем путям.
* **dup_vps.json** лежит рядом с `settings.json` и в git не попадает: в нём ключи. Модель описана в
  `vless2socks/dup_vps_model.py`.

## 1. Ключи и конфиги (Windows, в папке проекта)

```bat
python -m vless2socks.dup_vps_model gen-keys
python -m vless2socks.dup_vps_model wg-server --wan eth0 > wg0.conf
python -m vless2socks.dup_vps_model engarde-yml > engarde.yml
```

Заполните `dup_vps.json` (не указанные поля примут значения по умолчанию):

```json
{
  "enabled": true,
  "vps_host": "203.0.113.10",
  "engarde_port": 59401,
  "wg_port": 51820,
  "listen": "127.0.0.1:51999",
  "client_address": "10.77.0.2/32",
  "server_address": "10.77.0.1/24",
  "mtu": 1280,
  "keepalive": 25,
  "chains": ["<id служебной On-Bridge цепочки>"]
}
```

Если не хватает хоста, ключа клиента, публичного ключа сервера или цепочки, `enabled` сохраняется выключенным.
Что именно не так, покажет `python -m vless2socks.dup_vps_model show` (секреты в выводе скрыты).

## 2. VPS (Debian/Ubuntu amd64)

Скопируйте `setup.sh`, `wg0.conf` и `engarde.yml` в одну папку на VPS и выполните:

```sh
sudo bash setup.sh
```

Скрипт делает следующее:

* ставит `wireguard-tools`, `iptables` и `curl`;
* скачивает `engarde-server` (https://porech.github.io/engarde/master/linux/amd64/engarde-server) в `/usr/local/bin`;
* кладёт `/etc/engarde/engarde.yml`, ключи сервера: `listenAddr` = `0.0.0.0:59401`, `dstAddr` = `127.0.0.1:51820`,
  `clientTimeout`, `writeTimeout`;
* поднимает `/etc/wireguard/wg0.conf`: NAT клиента 10.77.0.2 через внешний интерфейс. Порт WireGuard снаружи закрыт,
  к нему обращается только engarde через `lo`;
* включает `net.ipv4.ip_forward`, а если активен ufw, открывает в нём `59401/udp`;
* создаёт systemd-юнит `engarde-server.service` и включает `wg-quick@wg0`.

Без `wg0.conf` скрипт сгенерирует ключи сервера сам. Публичный ключ клиента тогда передаётся так:
`CLIENT_PUB=<ключ> bash setup.sh`. Выведенный публичный ключ сервера впишите в `dup_vps.json`
(`server_public_key`). Переопределить параметры можно переменными окружения: `ENGARDE_PORT`, `WG_PORT`, `WAN`,
`WG_NET`, `CLIENT_IP`.

Проверка на VPS: `systemctl status engarde-server`, `wg show wg0` (после старта клиента появится `latest handshake`).

## 3. Клиент

1. Цепочка из `chains` должна работать в режиме конечного узла (у неё есть `bridge_port` 2000-2099). На входах
   `chain-in` и `bridge-in` UDP уже включён. bridge-in пропускает только сервер узла; адрес VPS туда добавляет
   `dup_vps_model.bridge_extra_dests(chain)` (вызов в `mods/chains/chains_watcher.py`).
2. Проверьте, что UDP проходит по обоим путям (DNS-запрос к 1.1.1.1 через каждый SOCKS5):

   ```bat
   python -m vless2socks.udp_dup check --upstream socks5://127.0.0.1:1888 --upstream socks5://127.0.0.1:<bridge_port>
   ```

   `OK` означает, что UDP по пути проходит. `FAIL ... REP=7` значит, что на входе выключен UDP; `no DNS reply` значит,
   что одно из звеньев режет UDP. Учтите: bridge-in пропускает только сервер узла и VPS, поэтому по пути моста
   DNS-проверка к 1.1.1.1 выдаст `FAIL`, это ожидаемо. Путь моста проверяют уже по статистике рабочего udp_dup
   (`rx_pkts` и `first` у пути растут).
3. Включите галочку «Дублирование через VPS» в карточке цепочки (веб-интерфейс вкладки «Цепочки», рядом с
   «Главный ∥ мост»; видна у служебной цепочки On-Bridge с сабцепочками). Галочка добавляет id цепочки в
   `dup_vps.json` (`chains`, `PATCH /api/chains/{cid} {"dup_vps": true}`); пока настройки VPS не готовы, она
   неактивна, а подсказка перечисляет, чего не хватает. Дальше мод «Цепочки» сам запускает udp_dup цепочки
   (`mods/chains/chains_units.py`; в собранном exe - `vless2socks.exe --udp-dup ...`), перезапускает его при падении
   (пауза 2, 4, 8 ... 60 с), останавливает при выключении галочки или остановке цепочки и перезапускает конечный узел
   при включении и выключении режима. Лог - `runtime\mods\chains\udp_dup_<id цепочки>.log`, статистика - в карточке
   («пути 2/2») и в `udp_dup_<id цепочки>.json` там же.

   Вручную, для отладки (аргументы для цепочки возвращает `dup_vps_model.udp_dup_argv(chain)`):

   ```bat
   python -m vless2socks.udp_dup --listen 127.0.0.1:51999 --remote 203.0.113.10:59401 ^
       --upstream socks5://127.0.0.1:1888 --upstream socks5://127.0.0.1:<bridge_port> ^
       --stats 10 --stats-file runtime\udp_dup_stats.json
   ```

4. Перезапустите конечный узел. `runner.write_config` видит `bridgeVia = 127.0.0.1:<bridge_port>` цепочки из
   `chains` с включённым режимом и вносит в конфиг xray три изменения:
   * добавляет outbound `dup-wg` (WireGuard на 127.0.0.1:51999);
   * основной outbound получает `dialerProxy: dup-wg`;
   * `sendThrough` и outbound `bridge-hop` удаляются.

   Остальные узлы и режимы не меняются.

Статистика (`--stats`): по каждому пути `alive`, `tx_pkts`/`rx_pkts`, `first` (сколько ответов этот путь доставил
первым), `dups`, `connects`/`failures`, `last_error`, `rtt_ms` (handshake WireGuard). В корне: `dropped_no_path`
(пакеты, для которых не было живого пути).

## Ограничения

* udp_dup запускается автоматически только у цепочки с сабцепочками (она работает как фронт + единицы). У обычной
  цепочки без сабцепочек его запускают вручную.
* `listen` один на все цепочки, поэтому дублирование включают одновременно только у одной цепочки.
* Настройки VPS (адрес, ключи, порты) меняют через CLI `dup_vps_model` или правкой `dup_vps.json`. В интерфейсе их нет.
* Цепочка ищется по `bridge_port`, который приходит из `bridgeVia`, через `chains_model.load()`. Если модуль недоступен,
  режим не включается и узел идёт через мост как обычно.
* Путь 1888 не должен сам идти через этот же конечный узел, иначе получится петля.
* `dialerProxy` поверх WireGuard проверен для VLESS/SOCKS-узлов. Для узла-WireGuard зависит от версии xray.
