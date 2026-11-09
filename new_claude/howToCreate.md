# Руководство по архитектуре и созданию изолированных инстансов Вендора C (howToCreate.md)

> [!NOTE]
> Данный материал и сопутствующие скрипты разработаны исключительно в исследовательских и образовательных целях для изучения архитектуры изоляции контейнеров/процессов в среде Linux (WSL2/WSLg), исследования криптографических подсистем Chromium OSCrypt/GNOME Keyring и сетевой маршрутизации сокетов.

В данном руководстве подробно описан процесс создания, изоляции, сетевой маршрутизации и обслуживания независимых экземпляров **GUI-приложения Вендора C (Linux / WSLg)**, **CLI-утилиты Вендора C (Windows)** и **CLI-утилиты Вендора C в WSL** в тестовой инфраструктуре `vless2socks`; с 30.10.2026 они ставятся для SystemProfile{N} (раздел 5).

---

## 1. Карта навигации: Что читать и зачем?

```mermaid
graph TD
    SkillMain["Скилл: claude-wsl-gui-manager"] -->|"Архитектура изоляции & Keyring"| GuideGUI["VENDOR_C_WSL_GUI_ENVIRONMENTS.md"]
    SkillMain -->|"Windows CLI & Credentials"| GuideCLI["VENDOR_C_CLI_ENVIRONMENTS.md"]
    SkillMain -->|"Скрипты автоматизации"| ToolkitReadme["new_claude/README.md"]
    SkillMain -->|"Пошаговое создание инстансов"| HowTo["new_claude/howToCreate.md"]
    SkillLauncher["Скилл: proxy-launcher-generator"] -->|"Стандарты ярлыков & multi-res ICO"| ToolkitReadme
    SkillTrouble["Скилл: wsl-gui-troubleshooting"] -->|"Отладка оконного цикла xdotool"| GuideGUI
```

| Ресурс / Файл | Назначение | Когда и зачем читать |
|---|---|---|
| [`claude-wsl-gui-manager` (Скилл)](file:///C:/Users/79251/.gemini/config/skills/claude-wsl-gui-manager/SKILL.md) | Главный скилл агента по изоляции инстансов Вендора C | **Основной источник правды.** Читать при добавлении новых изолированных профилей, исследовании архитектуры разделения сред, переносе данных и отладке связки ключей GNOME Keyring. |
| [`proxy-launcher-generator` (Скилл)](file:///C:/Users/79251/.gemini/config/skills/proxy-launcher-generator/SKILL.md) | Стандарт создания ярлыков, bat-файлов и иконок | Читать для изучения правил генерации ярлыков Windows, структуры каталога `C:\MyFiles\Proxy` (`ico`, `ink`, `bat`), генерации multi-res `.ico` и кодировок UTF-8 BOM. |
| [`wsl-gui-troubleshooting` (Скилл)](file:///C:/Users/79251/.gemini/config/skills/wsl-gui-troubleshooting/SKILL.md) | Руководство по отладке Linux GUI в WSLg | Читать при исследовании оконных циклов Electron, коллизий блокировок `SingletonLock` и интеграции с `xdotool`. |
| [`VENDOR_C_WSL_GUI_ENVIRONMENTS.md`](file:///C:/MyFiles/vless2socks/VENDOR_C_WSL_GUI_ENVIRONMENTS.md) | Руководство по GUI-приложению Вендора C | Читать для детального изучения Linux-составляющей: переменные окружения, сокеты виртуальной машины помощника, шина DBus, Secret Service и флаги Chromium. |
| [`VENDOR_C_CLI_ENVIRONMENTS.md`](file:///C:/MyFiles/vless2socks/VENDOR_C_CLI_ENVIRONMENTS.md) | Руководство по CLI-утилите Вендора C | Читать для изучения Windows-составляющей: переменная `CLAUDE_CONFIG_DIR`, диспетчер учетных данных Windows и автоматизация trust-диалогов. |
| [`new_claude/README.md`](file:///C:/MyFiles/vless2socks/new_claude/README.md) | Инструкция к набору автоматических скриптов | Читать для получения быстрых команд запуска генераторов инстансов, описания параметров и соответствия цветовых схем портам. |
| [`SYSTEM_PROFILE_SPEC.md`](file:///C:/MyFiles/vless2socks/SYSTEM_PROFILE_SPEC.md) | Сущность SystemProfile: служебный и логический номера, закрепление SystemProxy, имена `{L}_CLI`, GUI, переход 1015-1019, блоки реализации | Читать перед любой работой с SystemProfile и наборами Vendor C после перехода на SystemProfile. |
| [`SYSTEM_PROFILE_REPIN_SPEC.md`](file:///C:/MyFiles/vless2socks/SYSTEM_PROFILE_REPIN_SPEC.md) | Смена закреплённого SystemProxy у SystemProfile (только агентом) | Читать по промпту из модального окна "Смена SystemProxy" (`new_claude/prompts/system_profile_repin_prompt.md`). |
| [`new_claude/howToCreate.md`](file:///C:/MyFiles/vless2socks/new_claude/howToCreate.md) | Данный документ | Полное пошаговое руководство по созданию тестовых инстансов, исследовательской архитектуре и реестру изменений. |

---

## 2. Архитектура изоляции рабочих инстансов (Under the Hood)

В исследовательских целях инфраструктура разделена на две полностью автономные, изолированные среды:

### 2.1. GUI-приложение Вендора C (Linux / WSLg)

```mermaid
graph TD
    User(["Запуск GUI_{PORT}.lnk"]) --> VBS["run_claude_gui_{ID}.vbs"]
    VBS --> Check["verify_and_notify.py --port {PORT}"]
    Check -->|IP валиден| ToastSuccess["Mac UI Toast (4s Fadeout) & Exit 0"]
    Check -->|IP не валиден| ToastFail["Mac UI Toast (5s Fadeout) & Exit 1 (Защита)"]
    ToastSuccess --> WSL["wsl.exe -d Ubuntu /usr/local/bin/claude-gui-{ID}"]
    WSL --> Runtime["Изоляция XDG_RUNTIME_DIR (/run/user/1000/claude-{ID})"]
    WSL --> Keyring["Проверка DBUS_SESSION_BUS_ADDRESS и разблокировка GNOME Keyring"]
    WSL --> App["Бинарник Claude Desktop --proxy-server=socks5://127.0.0.1:{PORT}"]
    App --> Profile["USER_DATA_DIR (/home/ubuntu/.claude-{ID}/.config/Claude)"]
    App -->|SSO / Sign In| Browser["wsl-browser-open (Google Chrome в WSLg)"]
    Browser -->|SOCKS5 Proxy| Chrome["google-chrome-stable.binary --proxy-server=socks5://127.0.0.1:{PORT}"]
    Chrome -->|claude:// Callback| App
```

#### Принципы изоляции GUI:
1. **Дисковое пространство (Zero Shared State):**
   - Каждому инстансу назначается собственный изолированный каталог `HOME="/home/ubuntu/.claude-<id>"` и `USER_DATA_DIR="$HOME/.config/Claude"`.
   - Внутри размещаются независимые базы данных SQLite, IndexedDB, сессионные куки и конфигурационный файл `config.json`.
   - Это гарантирует полную независимость профилей и предотвращает блокировку параллельных окон файлом `SingletonLock`.
2. **Изоляция вспомогательных сокетов:**
   - Переменная `XDG_RUNTIME_DIR="/run/user/1000/claude-<id>"` направляет файловые сокеты `claude-cowork-vm.sock` и локальные PID-файлы в изолированную директорию, исключая коллизии между параллельными процессами.
3. **Криптографическая подсистема GNOME Keyring (Secret Service):**
   - Для работы системного шифрования Electron API `safeStorage.isEncryptionAvailable()` Chromium требует доступ к сервису `org.freedesktop.secrets`.
   - Инстансы связываются с общей сессионной шиной `DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus"`.
   - Лаунчер автоматически инициирует и разблокирует беспарольный брелок `login.keyring` (`lock-on-idle=false`, `lock-after=false`).
   - Флаг `--password-store=basic` устраняет всплывающие диалоги `Unlock Login Keyring`, гарантируя бесшовный запуск.
4. **Контроль оконных процессов:**
   - Проверка активного окна выполняется через `xdotool search --onlyvisible --pid "$MAIN_PID"`. Если окно уже открыто — вызывается `windowactivate`.
   - Фоновый процесс отслеживает закрытие окна и завершает только процессы соответствующего инстанса, не затрагивая соседние тестовые среды.
5. **SSO-авторизация через Google Chrome внутри WSLg:**
   - Установлен официальный Google Chrome для Linux (`google-chrome-stable`), бинарник защищён через `dpkg-divert` (`/usr/bin/google-chrome-stable.binary`).
   - Развернут динамический прокси-враппер `/usr/local/bin/wsl-browser-open`, автоматически определяющий активный сокет инстанса (`1015`, `1016`, `1017`, `1018`...), выделяющий профиль `~/.config/google-chrome-proxy-<порт>` и направляющий трафик через `--proxy-server="socks5://127.0.0.1:<port>"`.
   - При клике на «Continue with SSO» Chrome открывается внутри WSLg в том же прокси-контуре, а обратный callback `claude://` передаёт авторизационный токен в Claude Desktop.

---

### 2.2. CLI-утилита Вендора C (Windows Host)

```mermaid
graph TD
    CLI_User(["Запуск CLI_{PORT}.lnk"]) --> BAT["Vendor_C_Socket_{PORT}.bat"]
    BAT --> CheckCLI["verify_and_notify.py --port {PORT} --app 'Vendor C CLI'"]
    CheckCLI -->|IP валиден| Sync["vendor_c_sync.py (Кэш метаданных и IPC)"]
    CheckCLI -->|IP не валиден| Block["Запуск прерывается"]
    Sync --> Env["Установка CLAUDE_CONFIG_DIR=C:\\Users\\79251\\.claude-{ID}"]
    Env --> Proxy["Привязка HTTP_PROXY, HTTPS_PROXY, ALL_PROXY к сокету {PORT}"]
    Proxy --> Dir["cd /d 'Тестовая директория' (Преднастройка доверия проекта)"]
    Dir --> Exec["Исполняемый файл CLI"]
```

#### Принципы изоляции CLI:
1. **Каталог конфигурации `CLAUDE_CONFIG_DIR`:**
   - Для каждого профиля выделяется отдельная папка: `C:\Users\79251\.claude-2\`, `C:\Users\79251\.claude-3\` и т.д.
   - В каталоге автономно хранятся история команд `history.jsonl`, сессии, списки проектов и локальные настройки.
2. **Изоляция в Windows Credential Manager:**
   - CLI-утилита формирует уникальный SHA-256 хеш от пути к каталогу `CLAUDE_CONFIG_DIR` и сохраняет учетные данные в диспетчере Windows под изолированным ключом.
3. **Автоматизация тестовых рабочих пространств:**
   - В файл конфигурации профиля предзаполняется доверительный маркер `"hasTrustDialogAccepted": true` для рабочей директории (например, `C:\Users\79251\Downloads\Claude_maclaren`), что обеспечивает бесшовный запуск автоматизированных сценариев.

---

### 2.3. Сетевая верификация и Mac UI Уведомления (`verify_and_notify.py`)

Перед запуском вторичных тестовых сред выполняется предварительная диагностика:
1. **Сетевой аудит маршрута:** Скрипт запрашивает внешний IP через локальный SOCKS5-сокет (`127.0.0.1:<port>`) и сверяет его с параметрами ноды в `instances.json`.
2. **Защита от утечки в базовый шлюз:** Если порт сокета недоступен или трафик направляется через системный шлюз по умолчанию, выполнение прерывается с кодом `1`.
3. **Информационное всплывающее окно в стиле macOS UI:**
   - Располагается в нижнем правом углу экрана.
   - Оформление: macOS Dark Mode (`#1e1e24`), системный шрифт Segoe UI Variable, скругленный контур, бейдж `GUI vless2socks`.
   - **Успешный аудит:** Занимает ~0.3-0.5 секунды. Окно плавно появляется и отображается **4.0 секунды** (fadeout в фоне). Лаунчер мгновенно получает код `0`, и среда запускается **без задержек**.
   - **Сбой аудита:** Отображает красный индикатор несоответствия IP в течение **5.0 секунд**, после чего завершается с кодом `1` — запуск среды блокируется.

---

### 2.5. Браузерная SSO-аутентификация в WSLg и маршрутизация URI-схем

При нажатии «Continue with SSO» или «Sign In» внутри Claude Desktop Electron вызывает системный браузер. В условиях строгой сетевой изоляции WSL2 (netfilter сбрасывает любой прямой трафик вне loopback) открытие хостового Windows-браузера привело бы к разрыву изолированного контура.

```mermaid
sequenceDiagram
    participant CD as Claude Desktop (WSLg)
    participant WB as wsl-browser-open
    participant GC as Google Chrome (WSLg)
    participant Auth as Claude.ai SSO
    participant Wrap as claude-desktop (Wrapper)
    participant Real as /usr/lib/claude-desktop

    CD->>WB: BROWSER / xdg-open https://claude.ai/login
    WB->>WB: Определение SOCKS_PORT (1015..1018)
    WB->>GC: Запуск Chrome --proxy-server=socks5://127.0.0.1:{PORT} --user-data-dir=~/.config/google-chrome-proxy-{PORT}
    GC->>Auth: Вход в аккаунт через выделенный сокет
    Auth-->>GC: Редирект на claude://claude.ai/sso-callback?code=...
    GC->>Wrap: Вызов x-scheme-handler/claude (Политика AutoLaunchProtocols)
    Wrap->>Wrap: Нормализация URL (/sso-callback) + Поиск data-dir инстанса
    Wrap->>Real: /usr/lib/... --user-data-dir=... --proxy-server=... claude://...
    Real->>CD: SingleInstanceLock (second-instance event)
    Note over CD: Токен получен, сессия активирована!
```

#### Архитектурные элементы браузерного контура:
1. **Google Chrome внутри WSL2:**
   - Установлен пакет `google-chrome-stable`.
   - Защищен системной диверсией: `sudo dpkg-divert --add --rename --divert /usr/bin/google-chrome-stable.binary /usr/bin/google-chrome-stable`. Обновления пакетов через `apt` не затирают системные врапперы.
2. **Динамический маршрутизатор `wsl-browser-open` (`/usr/local/bin/wsl-browser-open`):**
   - Автоматически считывает активный SOCKS5-порт инстанса по порядку: `$ALL_PROXY`, `$HTTP_PROXY`, `$HOME` (`.claude-<id>`), переменные и аргументы родительских процессов, единственный запущенный Claude, базовый сокет WSL из `/etc/profile.d/herdr_claude_env.sh`. Если порт не определён, браузер не открывается (код 1), чтобы трафик не ушёл мимо сокета.
   - **Масштабирование на любой сокет:** связь "id ↔ сокет ↔ HOME" не вычисляется формулой. Её источник - развёрнутые лаунчеры `/usr/local/bin/claude-gui-<id>` (строки `export HOME="..."` и `--proxy-server="socks5://127.0.0.1:<порт>"`). Поэтому `add_vendor_c_gui_instance.py --id <любой> --port <любой>` сразу даёт свой Chrome `~/.claude-<id>/.config/google-chrome-proxy-<порт>` без правки скриптов. Каталог лаунчеров можно переопределить переменной `CLAUDE_GUI_BIN_DIR` (для тестов).
   - Изолирует профили браузера: для каждого сокета формируется собственный каталог `~/.config/google-chrome-proxy-<порт>`.
   - Запускает Chrome с флагами `--proxy-server="socks5://127.0.0.1:<PORT>"`, `--no-first-run`, `--no-default-browser-check` и отвязывает процесс в фон (`nohup ... &; disown; exit 0`).
3. **Chrome Managed Protocol Policy (`/etc/opt/chrome/policies/managed/claude-protocol.json`):**
   - Настроена директива `AutoLaunchProtocolsFromOrigins` для `claude://` из источников `https://claude.ai` и `https://*.claude.ai`.
   - Исключает появление блокирующих всплывающих окон с вопросом подтверждения запуска внешнего приложения.
4. **Умный обработчик протокола `claude-desktop` (`/usr/local/bin/claude-desktop`):**
   - Зарегистрирован как MIME-обработчик `x-scheme-handler/claude` в `/usr/share/applications/com.anthropic.Claude.desktop`.
   - Нормализует URL (преобразует устаревший платформенный путь `/sso-callback/desktop-app` в требуемый `app.asar` путь `/sso-callback`).
   - Находит рабочий инстанс и перенаправляет токен через механизм `SingleInstanceLock` Electron в целевой `--user-data-dir`. Если инстанс нужного сокета не запущен, запускает его через собственный лаунчер `claude-gui-<id>` (keyring, `XDG_RUNTIME_DIR`, контроль окна) и передаёт колбэк. Если инстанс определить нельзя, а запущено несколько, колбэк уходит в лаунчер базового сокета WSL; при неудаче обработчик завершается с ошибкой, а не отдаёт токен случайному инстансу.
   - **Защита Passthrough и предотвращение `net::ERR_NO_SUPPORTED_PROXIES`:**
     Если обертка вызывается с уже готовыми аргументами профиля (`--user-data-dir=`), она не добавляет повторные флаги, а сразу выполняет `exec "$REAL_CLAUDE" "$@"`. Все переменные извлекаются с ограничением `head -1` и очищаются от символов перевода строки `tr -d '\r\n'`, что исключает синтаксическое повреждение параметров прокси Chromium.
   - **Маршрутизация колбэка по `hop_nonce`:** Chrome передаёт `claude://` через `xdg-open`, и обработчик запускается от `systemd --user`. Поэтому по дереву процессов порт не определить, а запасной вариант "первый запущенный Claude" отдавал код чужому инстансу (например, 1015 вместо 1019; тот отвечал `Google sign-in code does not answer a sign-in this app started`). Теперь `wsl-browser-open` при открытии ссылки входа записывает порт в `/tmp/claude-sso-routes/nonce-<hop_nonce>` и `/tmp/claude-sso-routes/last`, а обработчик сначала ищет порт по `hop_nonce` из колбэка, затем по последнему запуску входа (не старше 15 минут).
5. **Прямой вызов в лаунчерах:**
   - В шаблоне `template_claude_gui.sh` и во всех `/usr/local/bin/claude-gui-<N>` для запуска окна используется прямой путь к бинарнику `/usr/lib/claude-desktop/claude-desktop`, сохраняя независимость GUI от протокольной обертки.

---

### 2.6. WSL CLI Claude N (Claude Code в WSL)

```mermaid
graph TD
    U(["{L}_WSL_CLI.lnk"]) --> BAT["Vendor_C_WslCli_N.bat"]
    BAT --> Check["verify_and_notify.py --port P --app 'Vendor C WSL CLI' --profile N"]
    Check -->|IP валиден| WSL["wsl.exe -d Ubuntu-24.04 -u ubuntu -- bash -l /usr/local/bin/claude-cli-N"]
    Check -->|IP не валиден| Stop["Запуск прерывается"]
    WSL --> Env["HOME=/home/ubuntu/.claude-N; HTTP(S)_PROXY=127.0.0.1:P+10000; ALL_PROXY=socks5h://127.0.0.1:P"]
    Env --> Guard["curl через прокси -> выходной IP; нет выхода - [BLOCKED]"]
    Guard --> Claude["~/.local/bin/claude --dangerously-skip-permissions (cwd /home/ubuntu/WslCli-Profile-N)"]
    Claude -->|/login| Browser["wsl-browser-open -> Chrome google-chrome-profile-N через 127.0.0.1:P"]
```

- Сеть WSL зеркальная: `127.0.0.1:P` внутри WSL - порт узла vless2socks в Windows; прямой выход из WSL закрыт изоляцией (`wsl-proxy-isolation`), поэтому без узла Claude Code просто не выходит в сеть, а лаунчер ещё и не запускает его.
- HOME общий с WSL GUI Claude N: один Chrome-профиль входа, одна папка профиля; конфиг Claude Code - `~/.claude` внутри этого HOME (у Claude Desktop - `~/.config/Claude`), они не пересекаются.
- Бинарник - в HOME профиля (`~/.local/bin/claude`, `~/.local/share/claude`): каждый профиль скачивает и обновляет его через свой узел.

---

### 2.4. Интеграция с карточками SystemProxy во vless2socks GUI

В режиме **«Обзор»** (`Overview`) интерфейса `vless2socks` карточки системных прокси сопоставляются с рабочими профилями:
1. **Нумерация профилей:**
   - **Профиль 1** ──► Порт `1015` (`C:\Users\79251\.claude.json`)
   - **Профиль 2** ──► Порт `1016` (`C:\Users\79251\.claude-2\.claude.json`)
   - **Профиль N** ──► Порт `1015 + (N - 1)` (`C:\Users\79251\.claude-N\.claude.json`)
2. **Индикация в карточке ноды:**
   - Желтый бейдж: `⚙️ System_Proxy ({N} профиль)`.
   - Персиковый бейдж: `👤 {идентификатор}` (при наличии активной сессии) или серый `👤 Не авторизован`.
   - Информационная строка портов и привязки профиля.
3. **Синхронизация в реальном времени:**
   - При старте CLI скрипт [`vendor_c_sync.py`](file:///C:/MyFiles/vless2socks/vendor_c_sync.py) считывает метаданные, кэширует в [`vendor_c_accounts.json`](file:///C:/MyFiles/vless2socks/vendor_c_accounts.json) и по IPC обновляет бейджи в окне vless2socks на лету.

---

## 3. Каталог исследовательских скриптов в [`new_claude/`](file:///C:/MyFiles/vless2socks/new_claude/)

- [`add_vendor_c_gui_instance.py`](file:///C:/MyFiles/vless2socks/new_claude/add_vendor_c_gui_instance.py) (алиас: `add_claude_gui_instance.py`) — Мастер развертывания нового GUI-инстанса в WSLg за 1 команду (профиль, keyring, шелл-лаунчер, VBS, иконка, ярлык `GUI_{PORT}.lnk`).
- [`add_vendor_c_cli_instance.py`](file:///C:/MyFiles/vless2socks/new_claude/add_vendor_c_cli_instance.py) (алиас: `add_claude_cli_instance.py`) — Мастер развертывания нового CLI-инстанса на Windows (профиль, батник с предстартовой проверкой, иконка, ярлык `CLI_{PORT}.lnk`).
- [`remove_vendor_c_socket.py`](file:///C:/MyFiles/vless2socks/new_claude/remove_vendor_c_socket.py) — Чистое удаление сокета: CLI_{PORT} в Windows, GUI_{PORT} в WSL и Chrome-профили сокета (раздел 6).
- [`reinstall_vendor_c_socket.py`](file:///C:/MyFiles/vless2socks/new_claude/reinstall_vendor_c_socket.py) — Чистая переустановка сокета: удаление + установка обоими мастерами с прежними параметрами + проверки (раздел 7).
- [`init_wsl_keyring.sh`](file:///C:/MyFiles/vless2socks/new_claude/init_wsl_keyring.sh) (в WSL: `/usr/local/bin/init-wsl-keyring.sh`) — Идемпотентный скрипт инициализации связки ключей GNOME Keyring.
- [`wsl-browser-open.sh`](file:///C:/MyFiles/vless2socks/new_claude/wsl-browser-open.sh) (в WSL: `/usr/local/bin/wsl-browser-open`) — Динамический SOCKS5-враппер Google Chrome для авторизации SSO в WSLg.
- [`claude-desktop-wrapper.sh`](file:///C:/MyFiles/vless2socks/new_claude/claude-desktop-wrapper.sh) (в WSL: `/usr/local/bin/claude-desktop`) — Перехватчик протокола `claude://` с передачей токена в `SingletonSocket` активного инстанса.
- [`chrome-protocol-policy.json`](file:///C:/MyFiles/vless2socks/new_claude/chrome-protocol-policy.json) — Политика Chrome `AutoLaunchProtocolsFromOrigins` для авто-вызова `claude://`.
- [`template_claude_gui.sh`](file:///C:/MyFiles/vless2socks/new_claude/template_claude_gui.sh) — Шаблон шелл-лаунчера в `/usr/local/bin/claude-gui-{ID}` с PID-контролем, DBus, HiDPI и привязкой браузера `export BROWSER="/usr/local/bin/wsl-browser-open"`.
- [`template_run_gui.vbs`](file:///C:/MyFiles/vless2socks/new_claude/template_run_gui.vbs) — Шаблон бесшумного VBS-скрипта запуска без появления консольных окон.
- [`create_desktop_shortcut.ps1`](file:///C:/MyFiles/vless2socks/new_claude/create_desktop_shortcut.ps1) — PowerShell-скрипт создания ярлыков `.lnk` с UTF-8 BOM и многослойными иконками.
- [`verify_and_notify.py`](file:///C:/MyFiles/vless2socks/new_claude/verify_and_notify.py) — Модуль проверки IP и рендерер Mac UI уведомления.
- [`verify_dual_socket_routing.py`](file:///C:/MyFiles/vless2socks/new_claude/verify_dual_socket_routing.py) — Диагностическая утилита проверки разделения сетевых маршрутов на сокетах 1015 и 1016.

---

## 4. Реестр выполненных изменений

1. **Сетевая изоляция WSL:** Сохранен базовый сетевой профиль WSL [`/etc/profile.d/herdr_claude_env.sh`](file:///etc/profile.d/herdr_claude_env.sh) на сокете **1015**. Вторичные инстансы переведены на локальный оверрайд переменных окружения и флаг `--proxy-server="socks5://127.0.0.1:<port>"`.
2. **Изоляция оконных процессов:** Устранен конфликт завершения чужих процессов — внедрен контроль окон через `xdotool`. Сокеты виртуальной машины изолированы через `XDG_RUNTIME_DIR="/run/user/1000/claude-<id>"`.
3. **Интеграция с GNOME Keyring:** Настроен автозапуск `gnome-keyring-daemon` с беспарольным `login.keyring` на `/run/user/1000/bus` и флаг `--password-store=basic` для исключения всплывающих диалогов.
4. **Сетевой аудит маршрута:** Внедрен предстартовый модуль `verify_and_notify.py` со сглаженным Mac UI уведомлением.
5. **Интерфейс vless2socks:** Добавлена индикация статуса тестовых профилей на вкладке «Обзор» с автосинхронизацией по IPC.
6. **Настройка тестовых каталогов CLI:** Профиль 2 настроен на работу с директорией `C:\Users\79251\Downloads\Claude_maclaren` с преднастройкой trust-диалога.
7. **Стандартизация ярлыков:** Установлен формат имен `GUI_{PORT}.lnk` и `CLI_{PORT}.lnk` с цветовой индикацией портов.
8. **SSO-авторизация и интеграция Google Chrome в WSLg:** Развернут официальный Google Chrome в WSL2, защищен диверсией бинарника `dpkg-divert`, установлен динамический враппер `wsl-browser-open` с определением SOCKS-порта, изоляцией профилей Chrome per-socket и сквозной передачей `claude://` обратно в Electron.
9. **Защита от синтаксических ошибок сетевого стека Chromium (`ERR_NO_SUPPORTED_PROXIES`):** Разделены зоны ответственности протокольного перехватчика и GUI-лаунчера. Лаунчеры запускают `/usr/lib/claude-desktop/claude-desktop` напрямую. Обертка `/usr/local/bin/claude-desktop` снабжена защитой passthrough (пропуск без изменений при наличии `--user-data-dir=`) и санитайзингом переводов строк `\n`, предотвращая сбой разбора конфигурации прокси в Chromium (код ошибки -336).
10. **Актуализация пула инстансов:** Настроены и развернуты инстансы 1 (сокет 1015), 2 (сокет 1016), 3 (сокет 1017) и 4 (сокет 1018) с поддержкой HiDPI, независимой геометрии окон и взаимного исключения блокировок.

---

## 5. Практическое руководство: установка SystemProfile{N}

Набор Vendor C ставится **для SystemProfile N** (служебный номер N, закреплённый SystemProxy на порту P, логический номер L - см. [`SYSTEM_PROFILE_SPEC.md`](../SYSTEM_PROFILE_SPEC.md) 5, 18). У каждого SystemProfile{N} три компонента, все ходят только через IP закреплённого SystemProxy и перед запуском проверяют IP со всплывающим окном в правом нижнем углу (`verify_and_notify.py --port P --profile N`):

| Компонент | Что это | Установка | Ярлык | Где живёт |
|---|---|---|---|---|
| **Claude Code CLI N** | Claude Code в Windows (консоль) | `add_vendor_c_cli_instance.py --profile N` | `{L}_CLI` | `%USERPROFILE%\.claude-N`, рабочая папка `C:\Vendor-C-Profiles\Cli-Profile-N`, батник `Vendor_C_Socket_P.bat` |
| **WSL GUI Claude N** | Claude Desktop в WSLg | `add_vendor_c_gui_instance.py --profile N` | `{L}_GUI` | `/home/<wsl_user>/.claude-N`, лаунчер `/usr/local/bin/claude-gui-N`, `run_claude_gui_N.vbs` |
| **WSL CLI Claude N** | Claude Code в WSL (консоль) | `add_vendor_c_wslcli_instance.py --profile N` | `{L}_WSL_CLI` | тот же `/home/<wsl_user>/.claude-N` (конфиг `~/.claude`, бинарник `~/.local/bin/claude`), лаунчер `/usr/local/bin/claude-cli-N`, рабочая папка `/home/<wsl_user>/WslCli-Profile-N`, батник `Vendor_C_WslCli_N.bat` |

Порядок установки нового SystemProfile{N}:
1. В GUI vless2socks: создать SystemProfile ("+ Профиль") и закрепить за ним узел с флагом System_Proxy (меню узла -> "Прикрепить к SystemProfile"). Без закрепления установщики отказываются работать (I2).
2. Перед шагами с сетью - замер утечек: `python new_claude\leak_check.py --baseline` (вне песочницы).
3. Компоненты (каждый отдельно, в любом наборе):
```cmd
python C:\proj\vless2socks\new_claude\add_vendor_c_cli_instance.py    --profile N
python C:\proj\vless2socks\new_claude\add_vendor_c_gui_instance.py    --profile N
python C:\proj\vless2socks\new_claude\add_vendor_c_wslcli_instance.py --profile N
```
4. Вход: CLI N - `/login` в консоли (браузер Windows); WSL GUI N и WSL CLI N - через Chrome в WSLg с профилем `google-chrome-profile-N` того же HOME (`BROWSER=/usr/local/bin/wsl-browser-open`), поэтому вход Google общий для GUI и CLI в WSL.
5. Проверка: карточка профиля в Обзоре показывает `CLI ✓  GUI ✓  WSL-CLI ✓`; повторный замер утечек.

Ярлыки ставятся в три места (Рабочий стол, `C:\MyFiles\Proxy\ink`, `C:\proj\vless2socks\proxys\ink`) и переименовываются вместе при смене логического номера.

**Установщик WSL CLI** (`add_vendor_c_wslcli_instance.py --profile N [--skip-install] [--distro D]`):
1. Лаунчер `/usr/local/bin/claude-cli-N` из `template_claude_wslcli.sh` (через `install` - новый inode, запущенная копия не ломается), HOME и рабочая папка.
2. Claude Code (нативная сборка, без Node) ставится в HOME профиля скриптом `https://claude.ai/install.sh` **через узел самого профиля** (`https_proxy=http://127.0.0.1:P+10000`); уже установленный не переустанавливается. Обновляется сам, через тот же прокси. `--skip-install` - без установки (например, у узла нет выхода); поставить позже повторным запуском.
3. Батник `C:\MyFiles\Proxy\Vendor_C_WslCli_N.bat` (копия в `proxys\`): проверка IP с тостом, затем `wsl.exe -d <distro> -u <user> -- bash -l /usr/local/bin/claude-cli-N` в консоли. Дистрибутив и пользователь - как у WSL GUI N (`run_claude_gui_N.vbs`), иначе `Ubuntu-24.04` / `ubuntu`.
4. Ярлыки `{L}_WSL_CLI.lnk` (цель - батник, иконка цвета порта).

Без SystemProfile (старый режим по порту) - `--id N --port P` у установщиков CLI и GUI, ярлыки `CLI_P` / `GUI_P`; для WSL CLI такого режима нет.

---

## 6. Чистое удаление сокета (CLI_{PORT} + GUI_{PORT} + Chrome в WSL)

Чистое удаление снимает всё, что мастера из раздела 5 создали для одного сокета, и не трогает соседние инстансы и общий контур.

```cmd
python C:\MyFiles\vless2socks\new_claude\remove_vendor_c_socket.py --port 1019 --dry-run   :: инвентаризация и план, ничего не меняет
python C:\MyFiles\vless2socks\new_claude\remove_vendor_c_socket.py --port 1019 --yes       :: удаление (с бэкапом)
```

**Как находится инстанс.** Id не задаётся вручную, а берётся из установленного: `CLAUDE_CONFIG_DIR` в `Vendor_C_Socket_{PORT}.bat` и лаунчер WSL `/usr/local/bin/claude-gui-<id>` с `--proxy-server="socks5://127.0.0.1:{PORT}"`. Ярлыки ищутся по тому, что они запускают (`.bat` / `.vbs` этого сокета или id), а не по имени, поэтому находятся и ярлыки с нестандартными именами. Если сокет привязан к нескольким id, удаление останавливается.

| Часть | Что удаляется |
|---|---|
| CLI (Windows) | `Vendor_C_Socket_{PORT}.bat`, `Claude_Socket_{PORT}.bat` в `C:\MyFiles\Proxy` и `proxys`; ярлыки CLI на Рабочем столе, в `Proxy\ink`, `proxys\ink`; профиль `%USERPROFILE%\.claude-<id>` (токены `.credentials.json`, история, сессии, скиллы); ключ `Claude Code-credentials-<hash>` в Credential Manager, если есть; запись `~/.claude-<id>` в `claude_homes` репозитория скиллов (`sources.json`, опубликовать скиллом skills-push); запись порта в кэше `vendor_c_accounts.json` / `claude_accounts.json` |
| GUI (Windows) | `run_claude_gui_<id>.vbs` в `C:\MyFiles\herdrCenter`; `Vendor_C_GUI_<id>.bat`, `Claude_GUI_<id>.bat`, `Claude_GUI_Socket_{PORT}.bat`; ярлыки GUI; **WSL CLI Claude N** (тот же HOME): `Vendor_C_WslCli_<id>.bat` и ярлыки `{L}_WSL_CLI` |
| GUI (WSL) | процессы инстанса (лаунчер, Claude Desktop, crashpad, cowork-helper, Chrome этого профиля, Claude Code WSL CLI); `/usr/local/bin/claude-gui-<id>` (и копия `claude-gui` для id 1), `/usr/local/bin/claude-cli-<id>`; рабочая папка WSL CLI `/home/<user>/WslCli-Profile-<id>` (попадает в бэкап); `/home/<user>/.claude-<id>` целиком: профиль Claude, keyring и **все Chrome-профили инстанса** `.config/google-chrome-proxy-*`; `/run/user/<uid>/claude-<id>`; Chrome-профиль сокета вне инстанса `/home/<user>/.config/google-chrome-proxy-{PORT}`; маршруты SSO сокета в `/tmp/claude-sso-routes` |

**Не удаляется:** общий контур (`wsl-browser-open`, обработчик `claude-desktop`, политика Chrome, иконки, `google-chrome-stable`), узел vless2socks этого сокета и сам сокет, Windows-Chrome `Chrome_Socket_{PORT}` и его профиль `Proxy{PORT}`, рабочая папка CLI из `cd /d` батника (`C:\Vendor-C-Profiles\Cli-Profile-N` у набора SystemProfile, `Downloads\Vendor_C_{PORT}` у остальных; только с `--purge-workdir`). SystemProfile сокета тоже не удаляется (это идентичность инстанса): после удаления профиля CLI `vendor_c_sync` переводит его почту в "не авторизован".

**Какой профиль у сокета (vendor_c_accounts.py).** Профиль сокета - CLI-профиль `%USERPROFILE%\.claude-N` того SystemProfile, который закреплён за портом ([`SYSTEM_PROFILE_SPEC.md`](../SYSTEM_PROFILE_SPEC.md), 9.1). Порт без SystemProfile аккаунта не имеет: таблицы портов, угадывания по номеру и запомненной почты из `instances.json` или кэша больше нет. `vendor_c_sync.py --port P` записывает почту в SystemProfile - через GUI (IPC `SP_SET_EMAIL`), а если GUI не запущен или он старой версии - прямо в `system_profiles.json`; `instances.json` он не пишет.

**Порядок и защита:**
1. Профиль CLI сначала переименовывается в `.removing-<время>`. Если CLI_{PORT} открыт, переименование не проходит и удаление останавливается, ничего не изменив.
2. Профиль текущей сессии Claude (`CLAUDE_CONFIG_DIR` процесса) удалить нельзя (только `--force-current`).
3. Останавливаются процессы GUI-инстанса и Chrome этого профиля/сокета.
4. Бэкап (по умолчанию, `--no-backup` выключает): `%USERPROFILE%\Documents\VlessBackups\sockets\socket_{PORT}_<время>\` - `windows_.claude-<id>.zip` и `wsl_home.tar.gz` (домашний каталог инстанса и Chrome-профиль сокета без кэшей браузера). Если бэкап WSL не удался, в WSL ничего не удаляется.
5. Удаление, затем повторная инвентаризация: `[SUCCESS] ... nothing of the instance is left`, иначе список остатков.

`--part cli` / `--part gui` удаляет только одну часть.

---

## 7. Чистая переустановка сокета

Чистая переустановка = чистое удаление (раздел 6) + установка набора мастерами из раздела 5 с теми же параметрами + проверки.

```cmd
python C:\MyFiles\vless2socks\new_claude\reinstall_vendor_c_socket.py --port 1019 --dry-run
python C:\MyFiles\vless2socks\new_claude\reinstall_vendor_c_socket.py --port 1019 --yes
python C:\MyFiles\vless2socks\new_claude\reinstall_vendor_c_socket.py --port 1022 --id 6 --color green --yes   :: сокет ещё не установлен: --id обязателен
```

1. **Параметры** берутся до удаления из установленного: id, цвет иконок CLI и GUI (`claude_<цвет>.ico` в ярлыках, `claude.ico` у GUI = `terracotta`), нестандартные имена ярлыков. Явные флаги `--id`, `--color` / `--cli-color` / `--gui-color`, `--cli-name` / `--gui-name` важнее; иначе берутся значения по умолчанию мастеров (`PORT_THEMES`).
2. **Удаление** по разделу 6 (с бэкапом). Если что-то осталось, установка не начинается.
3. **Установка**: `add_vendor_c_cli_instance.py --id --port --color [--name]`, затем `add_vendor_c_gui_instance.py --id --port --color [--name]` - тот же путь, что при первой установке, включая подключение скиллов (`add_profile.py`) и общий контур WSL. Для SystemProfile (режим `--profile N`) - с теми же `--profile N`, и если до удаления был WSL CLI Claude N, затем `add_vendor_c_wslcli_instance.py --profile N` (Claude Code в HOME ставится заново через узел профиля).
4. **Проверки**: лаунчер `claude-gui-<id>` использует сокет {PORT}; домашний каталог `/home/<user>/.claude-<id>`; `wsl-browser-open` сопоставляет этот HOME с сокетом {PORT}, то есть Chrome для входа откроется с профилем `~/.claude-<id>/.config/google-chrome-proxy-{PORT}` (сам профиль создаётся при первом входе); ярлыки `GUI_{PORT}` и CLI; `Vendor_C_Socket_{PORT}.bat` и профиль CLI; выход в интернет через сокет {PORT} и IP отличается от прямого.
5. Профили новые и пустые: войти заново в CLI_{PORT} (`/login`) и GUI_{PORT} (Google-вход откроет Chrome этого сокета).

---

## 8. Диагностика и проверка

### Проверка Secret Service в WSL:
```bash
wsl.exe -d Ubuntu bash -c "export DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus'; echo -n 'probe123' | secret-tool store --label='test' app probe; secret-tool lookup app probe && secret-tool clear app probe"
```

### Проверка системных логов шифрования:
```bash
wsl.exe -d Ubuntu bash -c "grep -E 'safeStorage|keyring|backend|active and logged in' /home/79251/.claude-2/.config/Claude/logs/main.log | tail -n 10"
```
