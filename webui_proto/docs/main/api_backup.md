## Бэкап, WSL-изоляция, Обновление
(агент backup-wsl-update, фаза C, 14.11.2026; требования - req_settings_misc.md (разделы Бэкап, WSL, Обновление),
решения - SPEC.md 2.6-2.8, 2.10)

Хост: `host_web/backup.py`, `host_web/wsl.py`, `host_web/update.py`. Бэкенд: `main_ui/backup.py`, `wsl.py`,
`update.py` (+ песочница `main_ui/sandbox/<то же>`). Фронт: `src/main/backup/` (`index.tsx`, `ui.tsx` - общие
`PageHead`, `Card`, `Field`, `StatusText`, `store` для трёх вкладок), `src/main/wsl/index.tsx`, `src/main/update/index.tsx`.

---

### Бэкап

Мастер-пароль наружу НЕ отдаётся: только `has_password` и SHA-256 отпечаток (`XXXX XXXX XXXX XXXX`, как
`backup_manager.compute_password_fingerprint`). Восстановление и заводской сброс - danger (токен), сброс ещё и
`confirm:"DELETE"`. Файловый диалог заменён полем пути и загрузкой файла (SPEC 2.10).

BACKUP = `{dir, default_dir, auto_enabled, interval_hours, last_backup_time ("-" если не было), has_password, fingerprint}`

#### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /backup | | BACKUP (op `backup.get`) |
| PATCH | /backup | `{dir?, auto_enabled?, interval_hours?}` | BACKUP. 422: пустая папка, интервал не число / ≤0 / > 8760 ч ("Интервал - число часов больше 0"), пустое тело. Целые часы пишутся int (как Tk) |
| PUT | /backup/password | `{password}` | `{has_password, fingerprint}` - .env + settings.json (`save_backup_password`). 422 пустой |
| POST | /backup/fingerprint | `{password}` | `{fingerprint}` - чистая функция бэкенда (фронт считает сам через WebCrypto, это запасной путь) |
| GET | /backup/list?dir= | | `{dir, items:[{filename, path, size_kb, modified}]}` - новые сверху; без dir - сохранённая папка |
| POST | /backup/export | `{dir?, password?}` | `{path, filename, last_backup_time}`. Без password - сохранённый; нет и его -> 409 `need_password` (фронт спрашивает разовый пароль, он не сохраняется). `save_all` на Tk-потоке, шифрование (PBKDF2) - в IPC-потоке. 409 `io` - ошибка записи. SSE `backup {event:"exported"}` |
| POST | /backup/restore | `{path, password?}` | danger. `{count, warnings:[]}` - все прокси остановлены, хост перечитал данные (часть `_restore_specific_backup` без messagebox: флаги, порты, автозапуск, трей, Telegram, язык, вкладки, группы, шапка, событие модам `backup_restored`). 404 файла нет, 409 `bad_password` (неверный пароль / битый файл), 409 `need_password`. SSE `backup {event:"restored", count}` + `nodes.changed {reason:"backup_restored"}` |
| POST | /backup/restore_upload | `{filename, data_b64, password?}` | то же; live - файл во временную папку, хосту путь, папка удаляется после; песочница - байты моку. 422 пустой / не base64 / > 64 МБ |
| POST | /backup/wipe | `{confirm:"DELETE"}` | danger. `{wiped:true, ...BACKUP}` - `wipe_all_sensitive_data(stop_all)`: остаётся один System Proxy, пароль стёрт. 422 без слова. SSE `backup {event:"wiped"}` + `nodes.changed {reason:"factory_reset"}` |
| POST | /backup/sandbox | `{reset:true}` | только песочница (e2e): сброс демо-состояния одной этой вкладки; live -> 409 |

#### Операции хоста WEB (host_web/backup.py)
| op | tk | danger | args | ответ / коды |
|---|---|---|---|---|
| backup.get | нет | | | BACKUP |
| backup.set | да | | `{dir?, auto_enabled?, interval_hours?}` | BACKUP; `bad_args`. Построенные Tk-виджеты (папка, чекбокс, интервал) обновляются, список - через `after` |
| backup.set_password | да | | `{password}` | `{has_password, fingerprint}`; `bad_args` |
| backup.list | нет | | `{dir?}` | `{dir, items}` |
| backup.export | нет | | `{dir?, password?}` | `{path, filename, last_backup_time}`; `need_password`, `io` |
| backup.restore | да | да | `{path, password?}` | `{count, warnings}`; `bad_args`, `not_found`, `need_password`, `bad_password` |
| backup.wipe | да | да | `{confirm:"DELETE"}` | `{wiped, ...BACKUP}`; `bad_args` |
Песочница (main_ui/sandbox/backup.py): папка `C:\Users\demo\Documents\VlessBackups`, пароль `demo`, три демо-снимка
(8 прокси); файлов не читает и не пишет, общие демо-узлы не трогает (restore / wipe - моки). Загруженный файл
проверяется по заголовку `HBAK\x01`; пароль - по маркеру `PWD:<пароль>\n` после заголовка (настоящий .hbak всегда
"неверный пароль"). + `backup.sandbox {reset}`.

#### SSE
- `backup` `{event: exported|restored|wiped|changed, ...}` - `changed` от опроса `backup.get` раз в 3 с при смене
  `last_backup_time` / пароля / папки / автобэкапа (автобэкап хоста, правка в Tk).

#### Фронт (src/main/backup/index.tsx)
`bk-tab`, `bk-error`; пароль `bk-password`, `bk-has-password`, `bk-fingerprint`, `bk-pwd`, `bk-pwd-eye`, `bk-pwd-save`,
`bk-pwd-fp` (отпечаток вводимого); папка `bk-folder`, `bk-dir`, `bk-dir-save`, `bk-dir-default`, `bk-auto`,
`bk-interval`, `bk-interval-err`, `bk-last`, `bk-auto-nopwd`, `bk-export`, `bk-restore-file`; список `bk-list`,
`bk-list-refresh`, `bk-list-row` (`data-file`), `bk-list-restore`, `bk-list-empty`, `bk-list-more` (>12);
диалоги `pwd-prompt` (`pwd-prompt-input`, `pwd-prompt-ok`), `bk-restore-dialog` (`bk-restore-path`,
`bk-restore-upload`, `bk-restore-pick`, `bk-restore-file-name`, `bk-restore-target`, `bk-restore-pwd`,
`bk-restore-err`, `bk-restore-confirm`), опасная зона `bk-danger`, `bk-wipe`, `wipe-dialog` (`wipe-input`,
`wipe-confirm` - активна только при точном `DELETE`). Интервал сохраняется по Enter / уходу фокуса (один PATCH).

---

### WSL-изоляция

Работу с WSL делает ХОСТ (как Tk-вкладка), бэкенд только передаёт. Ничего не будит WSL само: `wsl.status` без
`refresh` лишь проверяет локальный TCP-порт; refresh / apply / audit / remove - по одному фоновому заданию
(одновременно одно, иначе 409 `busy` "уже выполняется: <action>"). Журнал заданий - кольцевой буфер хоста (1000 строк,
номера `seq`), строки дублируются в журнал Tk-вкладки, если она построена. Тексты - русские строки Tk.

STATUS = `{module (bool|null - нет wsl-proxy-isolation), installed, distro, kernel_isolation, port:{port, ok,
latency_ms}|null, dns_protected, direct_leak, verdict, checked_at, busy: JOB|null, job: id|null}` (null - не проверялось)
JOB = `{id ("w<n>"), action: status|apply|audit|remove, state: running|done, ok, result, started, finished, port}`
LINE = `{seq, ts "HH:MM:SS", job, level: STEP|INFO|SUCCESS|ERROR|WARN|TIMESTAMP, msg}`

#### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /wsl/status?port=&refresh=0\|1 | | STATUS. refresh=1 запускает задание `status` (job в ответе; если занято - job null). 422 плохой порт |
| GET | /wsl/active_port | | `{port, sid, name, found}` - первый запущенный узел по `inst.get_listen()` (в Tk `inst.port`, которого нет - req 9.6); нет - 1015, found:false |
| POST | /wsl/apply | `{port}` | `{job, action}` - `firewall_isolate.apply_wsl_isolation(port)`, затем обновление статуса |
| POST | /wsl/audit | `{port}` | `{job, action}` - `isolation_tester.run_isolation_audit` (строки аудита идут в журнал); result `{dns_leak_protected, direct_leak_detected, verdict}` |
| POST | /wsl/remove | `{confirm:true, full_clean?, port?}` | `{job, action}` - `remove_wsl_isolation(full_clean)`; full_clean удаляет и /etc/nftables.conf, скрипт автозагрузки, строку в /etc/wsl.conf (без неё изоляция вернётся после перезапуска WSL - req 9.7). 422 без confirm |
| GET | /wsl/log?since= | | `{seq, epoch, lines:[LINE seq>since], jobs:[JOB] (до 30), busy}`; `epoch` меняется при перезапуске хоста / сбросе песочницы |
| DELETE | /wsl/log | | `{seq}` - очистить журнал (seq не сбрасывается) |
| POST | /wsl/sandbox | `{reset:true}` | только песочница (e2e); live -> 409 |

#### Операции хоста WEB (host_web/wsl.py)
| op | tk | args | ответ |
|---|---|---|---|
| wsl.status | нет | `{port?, refresh?}` | STATUS |
| wsl.active_port | да | | см. выше |
| wsl.apply / wsl.audit | нет | `{port}` | `{job, action}`; `bad_args` (порт), `busy` |
| wsl.remove | нет | `{confirm:true, full_clean?, port?}` | `{job, action}`; `bad_args`, `busy` |
| wsl.log | нет | `{since?}` | см. GET /wsl/log |
| wsl.clear_log | нет | | `{seq}` |
Задания - потоки хоста; ошибка задания - строка ERROR в журнале и `ok:false`, хост не падает. Модуль недоступен ->
строка "Модуль wsl-proxy-isolation недоступен.", `module:false`. Тестам: `host_web.wsl.modules()` (патчится на фейки),
`check_port()`, `reset()`. Не danger (по SPEC: подтверждение снятия - диалог фронта + `confirm:true`).
Песочница (main_ui/sandbox/wsl.py): задание - сценарий строк через 0.25 с без потоков (продвигается при каждом
вызове), дистрибутив `Ubuntu-24.04`, порт открыт для 1015 и портов запущенных демо-узлов; аудит без изоляции -
DIRECT (утечка), с изоляцией - ISOLATED. + `wsl.sandbox {reset}`.

#### SSE
- `wsl_log` LINE - каждая новая строка журнала (опрос `wsl.log` раз в 0.5 с; первая выборка процесса - история, не шлётся).
- `wsl_done` `{job, action, ok, result}` - задание завершилось. Фронт ещё и опрашивает `/wsl/log` раз в 0.8 с, пока
  его задание идёт (SSE может опоздать); тосты только для заданий, завершившихся при открытой вкладке.

#### Фронт (src/main/wsl/index.tsx)
`wsl-tab`, `wsl-card`, `wsl-busy` (`data-action`), `wsl-status`, `wsl-kernel`, `wsl-port` (localStorage
`v2s.webui.wsl.port`), `wsl-pick-port`, `wsl-port-status`, `wsl-dns`, `wsl-leak`, кнопки `wsl-apply`, `wsl-audit`,
`wsl-remove`, `wsl-refresh` (заблокированы, пока идёт задание; apply/audit - и при плохом порте), журнал
`wsl-log-card`, `wsl-log`, `wsl-log-line` (`data-level`), `wsl-log-empty`, `wsl-log-clear`, диалог `wsl-remove-dialog`
(`wsl-remove-full` - "Полная очистка", `wsl-remove-confirm`). Первое открытие за сессию хоста (checked_at null) -
одна проверка статуса, как при построении Tk-вкладки.

---

### Обновление

Состояние читается из полей хоста, которые показывают Tk-вкладка и кнопка шапки (`_update_result`,
`_update_checking`, `_update_downloading`, `_update_pct`, `_update_status`). Проверка = `check_updates_now(manual=True)`.
"Обновить версию" = `start_update` без askyesno: из исходников - только ссылка на релиз (фронт показывает её, сам ничего
не открывает); собранный .exe скачивается, проверяется, подменяет себя и хост ЗАВЕРШАЕТСЯ (все прокси остановятся) -
фронт сначала спрашивает, op - danger.

UPDATE = `{current, latest:{version, tag, page_url, notes (≤4000)}|null, available, checked_at, checking, downloading,
pct, phase, status_text, error, frozen}`; phase: `not_checked | checking | up_to_date | available | error |
downloading | failed | restarting`.

#### Эндпоинты (/api/main/...)
| Метод | Путь | Тело | Ответ |
|---|---|---|---|
| GET | /update | | UPDATE |
| POST | /update/check | | `{started, ...UPDATE}`; идёт проверка или скачивание - started:false |
| POST | /update/start | `{confirm:true}` | danger. Не frozen: `{frozen:false, open_url, version}`. Frozen: `{frozen:true, started:true, version, at}`, дальше фазы downloading -> restarting (или failed) по SSE. 422 без confirm, 409 `no_update` (сначала проверьте), 409 `busy` (уже скачивается) |
| POST | /update/sandbox | `{scenario?: available\|up_to_date\|error, frozen?, reset?}` | только песочница: `{scenario, ...UPDATE}`; live -> 409 |

#### Операции хоста WEB (host_web/update.py)
| op | tk | danger | args | ответ |
|---|---|---|---|---|
| update.state | нет | | | UPDATE |
| update.check | да | | | `{started, ...UPDATE}` (сбрасывает веб-фазу failed) |
| update.start | да | да | `{confirm:true}` | см. POST /update/start; коды `bad_args`, `no_update`, `busy` |
Скачивание - поток `update-download-web` (`updater.download` через `_subscription_fallback_proxies`, затем
`launch_swap`, затем `app._on_update_ready` -> выход через 300 мс). Ошибка -> фаза `failed`, текст `upd_failed`, лог хоста.
Песочница (main_ui/sandbox/update.py): текущая 1.4.2, проверка 1 с, сценарий по умолчанию `available` (9.9.9);
frozen - имитация прогресса 2 с и фаза restarting, ничего не скачивается и не завершается.

#### SSE
- `update` UPDATE (без `mock`) - опрос `update.state` раз в 1 с, при изменении. Фронт ещё опрашивает GET /update раз
  в 1 с, пока checking/downloading.

#### Фронт (src/main/update/index.tsx)
`upd-tab`, `upd-error`, `upd-card`, `upd-phase` (`data-phase`), `upd-current`, `upd-latest`, `upd-status`,
`upd-progress` (`data-pct`), `upd-check`, `upd-start` (только при available), `upd-page`, `upd-notes-toggle`,
`upd-notes`, `upd-open-url`, `upd-mock`, диалог `upd-confirm-dialog` (`upd-confirm`; текст разный для frozen / исходников).

---

### e2e и тесты
- `e2e/tests/main.backup.spec.ts` (7), `main.wsl.spec.ts` (7), `main.update.spec.ts` (6) - песочница; каждый файл
  в beforeEach сбрасывает только свою вкладку (`/backup/sandbox`, `/wsl/sandbox`, `/update/sandbox` с reset), чтобы
  параллельные файлы не мешали друг другу.
- `tests/test_host_web_backup.py` - host_web.backup / wsl / update на фейковых app и моках (без WSL, реестра, сети,
  скачивания и выхода).
