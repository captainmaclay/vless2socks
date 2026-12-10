# Specification: `SystemProfile`, Security Invariants `I1–I7` & Proxy Governance (`profiles-and-security-invariants`)

## Purpose

Описывает подсистему профильной изоляции **`SystemProfile`** (`mods/profiles/`, `SYSTEM_PROFILE_SPEC.md`, `SYSTEM_PROFILE_REPIN_SPEC.md`), криптографические и маршрутные инварианты безопасности **`I1–I7`**, управление наборами окружений (`{L}_CLI`, `{L}_GUI`, `{L}_WSL_CLI`, профили Chrome), 60-дневный журнал выходных IP (`ip_history.json`), рабочие пространства (`WorkSpace`), авто-ротацию `Watcher` (`auto_rotation.py`) и политику зашифрованных резервных копий `.hbak`.

---

## 1. `SystemProfile` Model & Architecture

### 1.1. Разделение служебной идентичности (`N`), логического порядка (`L`) и сокета (`P`)
- **`SystemProfile`** (`system_profiles.json` в `APP_DIR`, владелец — мод `mods/profiles/`) — логическая сущность, которая сама не слушает портов, а связывает изолированный набор рабочих окружений с ровно одним прокси-узлом с флагом `System_Proxy`:
  - **Служебный номер `id = N`:** выдаётся один раз при создании и определяет все пути на диске (`%USERPROFILE%\.claude-N`, `C:\Vendor-C-Profiles\Cli-Profile-N`, `/home/<wsl_user>/.claude-N`, `/home/<wsl_user>/.claude-N/.config/google-chrome-profile-N`, `/usr/local/bin/claude-gui-N`, `/usr/local/bin/claude-cli-N`). Благодаря этому перестановка карточек и смена прокси не сбрасывают авторизацию и локальные сессии.
  - **Логический номер `logical = L`:** определяет порядок отображения `{L}` и имена ярлыков (`{L}_CLI.lnk`, `{L}_GUI.lnk`, `{L}_WSL_CLI.lnk`); при вводе занятого номера два профиля атомарно обмениваются номерами с двухфазным переименованием ярлыков (`~tmp-<pid>-...` → финальное имя, с откатом при блокировке файла).
  - **Закреплённый порт `pinned_port = P` и `pinned_sid`:** порт и неизменяемый служебный идентификатор `Proxy-n` узла `System_Proxy`, через который обязан идти весь трафик компонентов профиля.

### 1.2. Семь жёстких инвариантов безопасности (`I1–I7`)

| Инвариант | Правило |
| --- | --- |
| **I1. Строго через IP своего узла** | Все компоненты `SystemProfile N` (`CLI`, `WSL GUI`, `WSL CLI`, `Chrome`) ходят в сеть исключительно через `127.0.0.1:P` своего закреплённого `System_Proxy` без прямого выхода и без скрытого обходного маршрута. |
| **I2. Нет закрепления — нет запуска** | Если `pinned_port == null`, закреплённый узел остановлен или на порту `P` запущен прокси с другим `pinned_sid`, лаунчер (`verify_and_notify.py`) жёстко блокирует старт набора. |
| **I3. Строгая уникальность узла, сервера и выходного IP** | Один прокси нельзя закрепить за двумя профилями; более того, `SP_PIN` и `repin_system_profile.py` **отказывают в закреплении**, если кандидат обращается к тому же серверу (`node_same_server` по `server_key = sha1(host:port)[:12]`) или имеет тот же подтверждённый выходной IP (`node_same_ip`), что и узел любого другого профиля. |
| **I4. Неизменность маршрута закреплённого узла** | У закреплённого узла заблокированы смена порта, снятие флага `System_Proxy` и удаление; вставка новой ссылки с другим выходом требует явного подтверждения предупреждения «Выходной IP изменится». |
| **I5. Неналожение служебных номеров `N` и контроль хвостов** | После удаления `SystemProfile N` его номер попадает в список `retired` и не переиспользуется, пока сканер хвостов (`profile_tails.py`) не подтвердит полное отсутствие каталогов, ярлыков и конфигов `Profile-N` в Windows и WSL. |
| **I6. Смена закрепления — только по регламенту перепривязки** | Кнопка `SystemProxy` не меняет порт на лету, а открывает диалог перепривязки по `SYSTEM_PROFILE_REPIN_SPEC.md` (только при остановленных процессах набора с перезаписью лаунчеров). |
| **I7. Уникальность логических номеров `L`** | Дубликаты `logical` невозможны; совпадение всегда разрешается атомарным обменом. |

### 1.3. История выходных IP (`ip_history.py`), `WorkSpace` и авто-ротация `Watcher` (`auto_rotation.py`)
- **60-дневная история IP (`ip_history.json`):** хранит результаты проверок выходного IP каждого прокси за последние `60` дней, рассчитывает длительность неизменности IP и входит в `.hbak`-бэкапы. Индикатор глобуса зелёный только если IP подтверждён в текущем сеансе работы процесса прокси.
- **Рабочие пространства (`workspaces.py`):** сужают область видимости групп и узлов в Обзоре и в `Watcher`; удаление прокси внутри `WorkSpace` лишь исключает его из подборки, не стирая сам инстанс из `instances.json`.
- **Авто-ротация `Watcher` (`auto_rotation.py`, `server_health.py`):** поддерживает пул лучших по рейтингу и задержке `N` VLESS + `M` AmneziaWG узлов активного `WorkSpace` (по умолчанию `15 + 5`) плюс все обязательные сервисные узлы (`System_Proxy`, `Work_Proxy`, `Telegram_Proxy`, `Bridge`, активные хопы цепочек), автоматически заменяя деградировавшие узлы.

### 1.4. Dual-Host Compatibility (`vless2socks` & `vless2socksLite`)
Один и тот же каталог `mods/profiles/` переносится без правок между **`vless2socks`** (Full) и **`vless2socksLite`** (Lite) и может работать одновременно на обеих копиях хоста без конфликтов:
- **Порт управления и IPC хоста:** клиент хоста (`host_api.py`, `profiles_console.py`, `vendor_c_accounts.py`) всегда использует `vless2socks.ipc_server.DEFAULT_IPC_PORT` (`10199` на Full, `10299` на Lite). Собственный контрольный порт мода вычисляется как `env_port(mod_port_var("profiles"), DEFAULT_IPC_PORT - 1)` → **`10198`** на Full и **`10298`** на Lite (с приоритетом переменной окружения `V2SLITE_MOD_PORT_PROFILES` → `V2S_MOD_PORT_PROFILES`), а неизменённый `manifest.json` (`"control_port": 10198`) автоматически сдвигается хостом Lite в `10298`.
- **Динамический бренд и изоляция UI/таскбара:** `host_api.HOST_NAME` определяется по `IPC_PORT_VAR` / `DEFAULT_IPC_PORT` (`"vless2socksLite"` на Lite, `"vless2socks"` на Full) и используется в `AppUserModelID` (`<HOST_NAME>.ProfilesConsole`), заголовке Tk-окна (`Пульт профилей - <HOST_NAME>`), трее (`<HOST_NAME>-profiles`), кнопке возврата и статусах.
- **Автономность без `APP_DIR/new_claude/`:** шаблоны промптов (`mods/profiles/prompts/*.md`), скрипт проверки IP перед запуском (`mods/profiles/verify_and_notify.py`, использующий IPC `NODE_LIST` в приоритете над `instances.json`) и встроенные фолбэки сканера хвостов (`profile_tails.py`: ярлыки, Credential Manager, `sources.json`, дистрибутив/пользователь WSL, `BACKUP_ROOT` от `backup_manager.DEFAULT_BACKUP_DIR`) подхватываются автоматически при отсутствии `APP_DIR/new_claude/`.
- **Политика Zero-Export:** мод `mods/profiles/` никогда не запрашивает `NODE_CONF` и не читает сырые VLESS/AWG URL, ключи или UUID — вся работа с узлами идёт по метаданным `NODE_LIST` (`sid`, `port`, `name`, `ip`, `country`, `server_key`, `on_bridge`).

### 1.5. `herdr` Session Lifecycle & Host No-Auto-Reboot Policy (10.12.2026)
- **Сессия `v2s-agy`:** Windows CLI профилей (`agy` и `{L}_CLI` через `agy_herdr.py` / `claude_herdr.py`) работают в панелях отдельного detached-сервера `herdr --session v2s-agy server`, поэтому закрытие или краш окна Windows Terminal не убивает запущенные сессии агентов (`herdr-server` остаётся жив, в логе лишь `client disconnected`).
- **Защита от тихой перезагрузки Windows Update:** процессы внутри `herdr` не переживают перезагрузку ОС, а активные часы Windows Update ограничены максимумом 18 ч (`09:00–03:00` оставляло открытым окно `03:00–09:00`). Чтобы Windows Update не перезагружал хост без подтверждения и не сбрасывал живые сессии (`reason=host shutdown` в `%APPDATA%\herdr\sessions\v2s-agy\herdr-server.log`), на хосте Windows Enterprise фиксируется политика в реестре (`gpupdate /target:computer /force`):
  - `HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU`: `NoAutoRebootWithLoggedOnUsers = 1`, `NoAutoUpdate = 0`, `AUOptions = 3` (фоновое скачивание, ручная установка/перезагрузка), `AUPowerManagement = 0`;
  - `HKLM\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings`: `RestartNotificationsAllowed2 = 1`.

---

## Requirements

### Requirement: Cross-Profile Isolation by Port, Server Endpoint & Exit IP (`I1–I4`)
При привязке прокси к `SystemProfile` (`SP_PIN` / `system_profiles.pin`) система MUST проверять наличие флага `System_Proxy`, отсутствие привязки к другому профилю, несовпадение `server_key` (`node_same_server`) и несовпадение выходного IP (`node_same_ip`) со всеми остальными закреплёнными профилями, а после привязки блокировать удаление узла, смену его порта и снятие флага `System_Proxy`.

#### Scenario: Отказ в привязке прокси с тем же сервером или выходным IP, что у другого профиля
- **GIVEN** `Profile-1` уже закреплён за `Proxy-10` с сервером `nl1.example.com:443` и выходным IP `203.0.113.10`
- **WHEN** выполняется `SP_PIN` для `Profile-2` на `Proxy-25`, который ведёт на тот же `nl1.example.com:443` (или имеет подтверждённый IP `203.0.113.10`)
- **THEN** операция отклоняется с кодом `node_same_server` (или `node_same_ip`), предотвращая связывание двух профилей по общему IP

---

### Requirement: Retired Service ID Quarantine Until Zero Disk Tails (`I5`)
Удалённый служебный номер `N` MUST удерживаться в `retired` и исключаться из выдачи новым профилям до тех пор, пока проверка `profile_tails` не подтвердит отсутствие всех связанных директорий и лаунчеров в Windows и WSL.

#### Scenario: Создание нового профиля при наличии неочищенных хвостов от удалённого `Profile-3`
- **GIVEN** `Profile-3` удалён из `system_profiles.json`, но на диске ещё осталась папка `%USERPROFILE%\.claude-3`
- **WHEN** создаётся новый `SystemProfile`
- **THEN** номер `3` остаётся в `retired` и пропускается, а новый профиль получает следующий чистый свободный номер

---

### Requirement: Live Disk Reload & Full `.hbak` Backup Inclusion
Мод `profiles` и хост MUST автоматически подхватывать атомарные внешние изменения `system_profiles.json` без перезапуска приложения, пропускать повреждённый/недописанный JSON без потери состояния в памяти и включать `system_profiles.json`, `logs/profile_tails.log` и `ip_history.json` в зашифрованные бэкапы `.hbak`.

#### Scenario: Создание и восстановление `.hbak`-бэкапа
- **GIVEN** настроены профили `SystemProfile`, цепочки и 60-дневная история IP
- **WHEN** создаётся зашифрованный `.hbak` (AES-256-GCM, 600 000 итераций PBKDF2) и восстанавливается на чистом состоянии
- **THEN** все инстансы, цепочки, `system_profiles.json` и `ip_history.json` полностью восстанавливаются, а модам рассылается событие `EVENT backup_restored`

---

### Requirement: Dual-Host Portability & Self-Contained Operation
Каталог `mods/profiles/` SHALL без модификаций работать в обоих хостах (`vless2socks` и `vless2socksLite`), автоматически изолируя контрольный порт (`DEFAULT_IPC_PORT - 1`), `AppUserModelID`, заголовки окон/трея и сохраняя полную работоспособность при отсутствии `APP_DIR/new_claude/`.

#### Scenario: Подключение `mods/profiles/` к `vless2socksLite` при одновременно работающем `vless2socks`
- **GIVEN** `vless2socks` запущен на IPC `10199` с модом `profiles` на контрольном порту `10198`, а тот же каталог `mods/profiles/` скопирован в `vless2socksLite` (IPC `10299`, без каталога `new_claude/`)
- **WHEN** `vless2socksLite` запускает мод `profiles`
- **THEN** мод занимает контрольный порт `10298`, использует `AppUserModelID = "vless2socksLite.ProfilesConsole"` и заголовок `"Пульт профилей - vless2socksLite"`, подключается строго к IPC `10299`, а диалоги промптов (`repin`, `install`, `delete`, `tails`), проверка IP (`verify_and_notify.py`) и сканер хвостов (`profile_tails.py`) работают через встроенные фолбэки `mods/profiles/` без `FileNotFoundError` и `ModuleNotFoundError`

---

### Requirement: Host Protection Against Unattended Windows Update Reboots for Live `herdr` Sessions
Рабочая станция с активной сессией `herdr` (`v2s-agy`) SHALL быть настроена политикой Windows Update без автоматической установки и перезагрузки при залогиненном пользователе (`NoAutoRebootWithLoggedOnUsers = 1`, `AUOptions = 3`, `AUPowerManagement = 0`, `RestartNotificationsAllowed2 = 1`), чтобы обновления ОС/драйверов не завершали сервер `herdr` (`reason=host shutdown`) вне активных часов.

#### Scenario: Выход обновлений драйверов или прошивок вне активных часов при открытых сессиях `herdr`
- **GIVEN** в сессии `herdr` `v2s-agy` работают процессы `agy` / `claude`, а локальное время выходит за пределы 18-часового окна `ActiveHours`
- **WHEN** Windows Update обнаруживает и скачивает обновления ОС, драйверов или прошивок
- **THEN** система не запускает автоматическую установку и не инициирует тихую перезагрузку хоста, а ограничивается уведомлением пользователя, сохраняя процессы внутри `herdr` запущенными
