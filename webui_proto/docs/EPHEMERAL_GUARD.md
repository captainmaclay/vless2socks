# Страж эфемерных портов (19.11.2026)

Модуль `vless2socks/ephemeral_guard.py`, тест `tests/test_host_web_ephemeral_guard.py`.

## Зачем

Замер 19.11: из 16384 портов динамического диапазона (49152-65535) занято 10-14 тыс. Больше всех держат xray
самого vless2socks: chain-35.front, chain-35.unit-2, xray-direct :1017, chain-30, xray-direct :1134. У каждого
по 1000-1500 ESTABLISHED и 400-760 Bound. Это висящие keep-alive соединения проб observatory, к ним добавляется
TIME_WAIT от проб python. Когда диапазон кончается, connect падает с WSAEADDRINUSE / 10055.

## Что делает

| Шаг | Как |
|---|---|
| Диапазон | `netsh int ipv4 show dynamicport tcp`, один раз; не прочитался — 49152+16384 |
| Замер | `GetExtendedTcpTable(TCP_TABLE_OWNER_PID_ALL)`, IPv4 и IPv6, раз в 30 с (с уровня warn — раз в 10 с). Считаются уникальные локальные порты диапазона, по состояниям и по pid |
| Bound | В этой таблице их нет. Не чаще раза в 15 мин дочерний powershell с пониженным приоритетом делает CIM-запрос `MSFT_NetTCPConnection State=100` (30-40 с). Его порты объединяются с портами таблицы (почти все совпадают), а не складываются |
| Свои pid | Только по пути exe внутри папки приложения (xray*, mihomo, python/pythonw, vless2socks). Имя образа само по себе ничего не решает. Роль процесса берётся из `runtime/mods/chains/<роль>/pid`, иначе «образ :первый listen-порт» |
| Пороги | warn 60 %, act 75 %, critical 90 % (`WARN_PCT`, `ACT_PCT`, `CRITICAL_PCT`) |
| Лог | `logs/ephemeral_guard.log` и `log` из `start()` с префиксом `ephemeral:`. Смена уровня пишется сразу, тот же уровень повторно — не чаще раза в 5 мин |

## Очистка (act и critical, не чаще раза в 2 мин)

* **С правами администратора.** Закрываются (`SetTcpEntry`, `DELETE_TCB=12`) только IPv4 ESTABLISHED,
  у которых обе стороны loopback, клиент — наш xray, а сервер — listen-порт нашего xray. Порты 10199 (IPC),
  10198 и 8765 (web UI) не трогаются. В каждой группе (pid клиента, pid сервера, порт сервера) остаются
  64 самых молодых соединения, закрываются только те, что видны дольше 5 мин, за проход не больше 200.
  Внешние адреса, чужие процессы и IPv6 не трогаются никогда.
* **Без прав** (или если `SetTcpEntry` вернул 5 / 317): ничего не закрывается, процессы не убиваются.
  `on_pressure(report)` получает виновников, и watcher решает, перезапускать ли самого жадного xray штатно.
* TIME_WAIT и Bound освободить нельзя, они попадают только в отчёт.
* `dry_run=True` пишет в лог, что закрыл бы, и ничего не закрывает.

## API

```python
from vless2socks import ephemeral_guard
ephemeral_guard.start(on_pressure=None, dry_run=False, interval_s=30, log=None, bound_probe_s=900)  # -> Thread
ephemeral_guard.stop()
ephemeral_guard.snapshot()  # -> {"pct", "level", "used", "size", "range", "by_state", "by_pid",
                            #     "ours_by_pid", "culprits", "bound", "bound_extra", "admin", "dry_run", "at", "action"}
```

`report` в `on_pressure`: `{"level", "pct", "mode": "close"|"report"|"dry_run", "candidates", "closed",
"failed", "culprits": [{"pid", "role", "image", "ports", "established", "bound"}], "time_wait", "admin"}`.
Колбэк вызывается в режимах report и dry_run, а в режиме close только на critical.
