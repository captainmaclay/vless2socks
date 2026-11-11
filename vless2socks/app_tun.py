"""TUN для приложений: трафик выбранных программ (TCP и UDP) — в выбранный прокси.

Discord и подобные программы ходят в сеть сами, мимо --proxy-server: голос идёт
по UDP из нативного модуля. Перехватить его можно только на уровне системы —
виртуальным адаптером (TUN). Делает это mihomo (тот же бинарник, что держит
AmneziaWG):

* TUN-адаптер ``v2s-apps`` с маршрутами по умолчанию (auto-route);
* правила ``PROCESS-NAME,<программа>,<прокси>`` — соединения программы уходят в
  локальный SOCKS5 прокси vless2socks (127.0.0.1:<порт>, с UDP);
* всё остальное (``MATCH``) — прямо, но через тот же интерфейс, что был основным до
  включения (например туннель Happ), поэтому для остальной системы ничего не меняется;
* системный DNS не трогается (dns-mode: disabled).

TUN-адаптер создаётся только с правами администратора. Поэтому mihomo запускает
маленький помощник PowerShell через UAC (``runas``). Помощник:
  - гасит mihomo, когда появился файл ``stop``, когда закрылся vless2socks (PID
    родителя) или когда пропал основной интерфейс (иначе у системы пропал бы выход в сеть);
  - раз в секунду пишет ``status.json`` — по нему GUI видит, что TUN работает.
"""

from __future__ import annotations

import ctypes
import filecmp
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger
from .noconsole import no_window_kwargs
from .paths import APP_DIR

log = get_logger("app_tun")

__all__ = ["AppRule", "AppTunError", "AppTunManager", "TUN_NAME", "build_tun_config", "parse_apps", "previous_egress",
           "task_state", "install_task", "uninstall_task", "TASK_NAME", "TASK_USABLE"]

TUN_NAME = "v2s-apps"
OUT_TAG = "out"
#: Маршруты TUN: четыре /2 - уже, чем /1 у Happ и прочих VPN-клиентов, поэтому выигрывают у них.
SPLIT_ROUTES = ("0.0.0.0/2", "64.0.0.0/2", "128.0.0.0/2", "192.0.0.0/2")
#: Если статус не обновлялся дольше - помощник умер, TUN считаем выключенным.
HEARTBEAT_STALE = 6.0
#: "starting" is written every second as well; older than this - the helper died while starting
STARTING_STALE = 15.0
#: Группа fallback (несколько прокси у приложения): чем и как часто проверяется, жив ли прокси
FALLBACK_URL = "http://www.gstatic.com/generate_204"
FALLBACK_INTERVAL = 30


class AppTunError(RuntimeError):
    """TUN не включился; текст — для пользователя."""


@dataclass
class AppRule:
    """Программы (имена .exe), чей трафик идёт в SOCKS5 host:port.

    Мод "Приложения" (apps_model.py): у группы приложения может быть несколько прокси (`ports`, по порядку) -
    тогда в mihomo это группа fallback ``app-<group>``: трафик идёт через первый живой прокси, упавший
    передаёт его следующему. `port` - первый из них (совместимость: один прокси = прежнее правило)."""

    apps: list[str]
    port: int = 0
    host: str = "127.0.0.1"
    label: str = ""
    ports: list[int] = field(default_factory=list)
    group: str = ""

    def __post_init__(self) -> None:
        if not self.ports and self.port:
            self.ports = [int(self.port)]
        if self.ports and not self.port:
            self.port = int(self.ports[0])

    @property
    def proxy_name(self) -> str:
        return f"socks-{self.port}"

    @property
    def target(self) -> str:
        """Куда правило шлёт трафик: прокси или группа fallback."""
        if len(self.ports) > 1:
            return f"app-{self.group or self.port}"
        return self.proxy_name


def parse_apps(text: Any) -> list[str]:
    """"Discord.exe, Telegram" -> ["Discord.exe", "Telegram.exe"]; дубликаты убираются."""
    items = text if isinstance(text, (list, tuple)) else str(text or "").replace(";", ",").split(",")
    out: list[str] = []
    for raw in items:
        name = Path(str(raw).strip().strip('"')).name
        if not name:
            continue
        if not name.lower().endswith(".exe"):
            name += ".exe"
        if name.lower() not in {n.lower() for n in out}:
            out.append(name)
    return out


def previous_egress() -> str:
    """Интерфейс, через который система ходит в интернет сейчас (до нашего TUN).

    Find-NetRoute учитывает и маршруты чужих TUN (Happ: 0.0.0.0/1 + 128.0.0.0/1), поэтому
    "остальной" трафик после включения пойдёт ровно туда же, куда шёл раньше.
    """
    if sys.platform != "win32":
        return ""
    cmd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
           "(Find-NetRoute -RemoteIPAddress 1.1.1.1 -ErrorAction SilentlyContinue | "
           "Where-Object { $_.InterfaceAlias } | Select-Object -First 1).InterfaceAlias")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                           capture_output=True, timeout=20, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError):
        return ""
    alias = r.stdout.decode("utf-8", "replace").strip().lstrip("﻿")
    return "" if alias == TUN_NAME else alias


def build_tun_config(rules: list[AppRule], egress: str = "") -> dict[str, Any]:
    """Конфиг mihomo: TUN, правила по процессам -> SOCKS5 прокси, остальное -> прямо через egress."""
    proxies: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    lines: list[str] = []
    seen: set[str] = set()
    for rule in rules:
        names = []
        for port in rule.ports:
            name = f"socks-{int(port)}"
            names.append(name)
            if name not in seen:
                seen.add(name)
                proxies.append({"name": name, "type": "socks5", "server": rule.host, "port": int(port), "udp": True})
        if len(names) > 1 and rule.target not in seen:
            seen.add(rule.target)
            # первый живой по порядку; проверка через сам прокси, раз в 30 с
            groups.append({"name": rule.target, "type": "fallback", "proxies": names,
                           "url": FALLBACK_URL, "interval": FALLBACK_INTERVAL, "lazy": False})
        for app in parse_apps(rule.apps):
            lines.append(f"PROCESS-NAME,{app},{rule.target}")
    out: dict[str, Any] = {"name": OUT_TAG, "type": "direct", "udp": True}
    if egress:
        # Иначе "прямой" трафик ушёл бы в наш же TUN (петля) или мимо туннеля Happ.
        out["interface-name"] = egress
    proxies.append(out)
    lines.append(f"MATCH,{OUT_TAG}")
    cfg: dict[str, Any] = {
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "find-process-mode": "strict",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "tun": {
            "enable": True,
            "stack": "mixed",
            "device": TUN_NAME,
            "auto-route": True,
            "auto-detect-interface": not egress,
            "strict-route": False,
            "dns-mode": "disabled",  # системный DNS не трогаем
            "dns-hijack": [],
            # Уже, чем у чужих TUN: Happ ставит 0.0.0.0/1 + 128.0.0.0/1, и наш 0.0.0.0/0 (по умолчанию)
            # проигрывал бы им - трафик в TUN просто не попадал. Локальные сети (/24 и уже) не задеваем.
            "route-address": list(SPLIT_ROUTES),
            "mtu": 9000,
        },
        "proxies": proxies,
        "rules": lines,
    }
    if groups:
        cfg["proxy-groups"] = groups
    return cfg


HELPER_PS1 = r'''param([string]$Exe, [string]$Dir, [int]$ParentPid, [string]$Egress, [string]$TunName = 'v2s-apps', [string]$InDir = '')
# Помощник vless2socks "TUN для приложений": запущен с правами администратора (UAC или задача планировщика).
# $Dir - status.json, лог, рабочая папка mihomo; $InDir - config.yaml и файл stop от vless2socks (по умолчанию $Dir).
$ErrorActionPreference = 'Continue'
if (-not $InDir) { $InDir = $Dir }
$status = Join-Path $Dir 'status.json'
$stop = Join-Path $InDir 'stop'
$log = Join-Path $Dir 'mihomo.log'
$work = Join-Path $Dir 'work'
function W([string]$state, [string]$msg, [int]$procId) {
    $o = @{ state = $state; msg = $msg; pid = $procId; ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }
    [IO.File]::WriteAllText($status, ($o | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
}
function TunError() {
    $line = Get-Content $log -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_ -match 'level=(error|fatal)' } | Select-Object -Last 1
    if ($line -match 'msg="(.*)"') { return $Matches[1] }
    return $line
}
# Job с KILL_ON_JOB_CLOSE: если помощника убьют, mihomo (а с ним TUN и маршруты) умрёт вместе с ним
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public static class V2sJob {
  [StructLayout(LayoutKind.Sequential)] struct BASIC { public long a; public long b; public uint LimitFlags; public UIntPtr c; public UIntPtr d; public uint e; public UIntPtr f; public uint g; public uint h; }
  [StructLayout(LayoutKind.Sequential)] struct IOC { public ulong a, b, c, d, e, f; }
  [StructLayout(LayoutKind.Sequential)] struct EXT { public BASIC B; public IOC I; public UIntPtr p1, p2, p3, p4; }
  [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr a, string n);
  [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr j, int c, ref EXT i, uint l);
  [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
  public static IntPtr Bind(IntPtr proc) {
    IntPtr j = CreateJobObject(IntPtr.Zero, null);
    EXT e = new EXT(); e.B.LimitFlags = 0x2000;
    SetInformationJobObject(j, 9, ref e, (uint)Marshal.SizeOf(typeof(EXT)));
    AssignProcessToJobObject(j, proc);
    return j;
  }
}
"@
Remove-Item $stop -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $work | Out-Null
if ($InDir -ne $Dir) {
    try { Copy-Item -Force (Join-Path $InDir 'config.yaml') (Join-Path $Dir 'config.yaml') -ErrorAction Stop }
    catch { W 'stopped' ('нет конфигурации TUN: ' + $_.Exception.Message) 0; exit 1 }
}
W 'starting' 'запуск mihomo' 0
try {
    $p = Start-Process -FilePath $Exe -ArgumentList @('-d', ('"' + $work + '"'), '-f', ('"' + (Join-Path $Dir 'config.yaml') + '"')) `
         -WindowStyle Hidden -PassThru -RedirectStandardOutput $log -RedirectStandardError ($log + '.err')
    $script:job = [V2sJob]::Bind($p.Handle)
} catch {
    W 'stopped' ('mihomo не запустился: ' + $_.Exception.Message) 0
    exit 1
}
$reason = 'остановлен'
$n = 0
$up = $false
try {
    while ($true) {
        if ($p.HasExited) { $reason = 'mihomo завершился (код ' + $p.ExitCode + '): ' + (TunError); break }
        if (Test-Path $stop) { break }
        if (-not (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)) { $reason = 'vless2socks закрыт'; break }
        $err = TunError
        if ($err -match 'TUN') { $reason = $err; break }
        if ($n % 5 -eq 0) {
            $t = Get-NetAdapter -Name $TunName -ErrorAction SilentlyContinue
            if ($t -and $t.Status -eq 'Up') { $up = $true }
            elseif ($up) { $reason = 'адаптер ' + $TunName + ' пропал'; break }
            if ($Egress) {
                $a = Get-NetAdapter -Name $Egress -ErrorAction SilentlyContinue
                if (-not $a -or $a.Status -ne 'Up') { $reason = 'пропал интерфейс ' + $Egress; break }
            }
        }
        if ($up) { W 'running' '' $p.Id }
        elseif ($n -gt 20) { $reason = 'адаптер ' + $TunName + ' не появился за 20 с'; break }
        else { W 'starting' 'mihomo поднимает адаптер' $p.Id }
        Start-Sleep -Milliseconds 1000
        $n++
    }
} finally {
    if (-not $p.HasExited) {
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        $p.WaitForExit(5000) | Out-Null
    }
    W 'stopped' $reason 0
    Remove-Item $stop -ErrorAction SilentlyContinue
}
'''


# ── Задача планировщика (мод "Приложения", решение пользователя 06.11.2026) ──
# Watcher поднимает TUN сам (ночью, после сна), поэтому UAC на каждый подъём не годится. Один раз с UAC
# ставится задача Windows с наивысшими правами; дальше vless2socks только запускает её (schtasks /Run).
# Чтобы это не стало обходом UAC для любого процесса пользователя, всё, что задача исполняет с правами
# администратора (task.ps1, helper.ps1, mihomo.exe), лежит в %ProgramData%\vless2socks\app-tun с ACL "пишут только
# администраторы и SYSTEM". От пользователя задача берёт только данные: request.json (PID, интерфейс - проверяются)
# и config.yaml из %LOCALAPPDATA%\vless2socks\app-tun; статус и лог пишет в защищённую папку (читать могут все).
TASK_PATH = "\\vless2socks\\"
TASK_LEAF = "AppTun"
TASK_NAME = TASK_PATH + TASK_LEAF
#: Состояния task_state(), при которых задача поднимает TUN без UAC. "mihomo_old": в защищённой папке прежний mihomo,
#: он продолжает работать, окно только предлагает обновить его.
TASK_USABLE = ("ok", "mihomo_old")

TASK_PS1 = r"""# vless2socks AppTun: запускается задачей планировщика с наивысшими правами (без UAC).
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$in = Join-Path $env:LOCALAPPDATA 'vless2socks\app-tun'
$status = Join-Path $here 'status.json'
function Fail([string]$m) {
    $o = @{ state = 'stopped'; msg = $m; pid = 0; ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }
    [IO.File]::WriteAllText($status, ($o | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
    exit 1
}
try { $r = Get-Content (Join-Path $in 'request.json') -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Fail 'нет запроса от vless2socks' }
$procId = 0
if (-not [int]::TryParse([string]$r.pid, [ref]$procId) -or $procId -le 0) { Fail 'неверный PID в запросе' }
# config.yaml пишет процесс пользователя, а mihomo его исполнит с правами администратора: пропускаем только тот вид,
# который строит vless2socks (build_tun_config): socks5 на 127.0.0.1, direct "out", группы fallback, правила по процессам.
try { $c = Get-Content (Join-Path $in 'config.yaml') -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Fail 'конфигурация TUN не читается' }
$allowedTop = @('allow-lan', 'mode', 'log-level', 'ipv6', 'find-process-mode', 'geo-auto-update', 'profile', 'tun', 'proxies', 'rules', 'proxy-groups')
foreach ($k in $c.PSObject.Properties.Name) { if ($allowedTop -notcontains $k) { Fail ('лишний ключ в конфигурации TUN: ' + $k) } }
if ($c.'allow-lan' -ne $false -or $c.tun.device -ne 'v2s-apps' -or $c.tun.enable -ne $true) { Fail 'неверная конфигурация TUN' }
foreach ($k in $c.tun.PSObject.Properties.Name) {
    if (@('enable', 'stack', 'device', 'auto-route', 'auto-detect-interface', 'strict-route', 'dns-mode', 'dns-hijack', 'route-address', 'mtu') -notcontains $k) { Fail ('лишний ключ tun: ' + $k) }
}
$names = @{}
foreach ($p in @($c.proxies)) {
    $ok = ($p.type -eq 'socks5' -and $p.server -eq '127.0.0.1' -and $p.name -match '^socks-\d+$') -or ($p.type -eq 'direct' -and $p.name -eq 'out')
    foreach ($k in $p.PSObject.Properties.Name) { if (@('name', 'type', 'server', 'port', 'udp', 'interface-name') -notcontains $k) { $ok = $false } }
    if (-not $ok) { Fail ('недопустимый прокси в конфигурации TUN: ' + $p.name) }
    $names[$p.name] = $true
}
foreach ($g in @($c.'proxy-groups')) {
    if ($null -eq $g) { continue }
    if ($g.type -ne 'fallback' -or $g.name -notmatch '^app-[a-z0-9_.-]+$' -or $g.url -ne 'http://www.gstatic.com/generate_204') { Fail ('недопустимая группа: ' + $g.name) }
    foreach ($k in $g.PSObject.Properties.Name) { if (@('name', 'type', 'proxies', 'url', 'interval', 'lazy') -notcontains $k) { Fail ('лишний ключ группы: ' + $k) } }
    foreach ($m in @($g.proxies)) { if (-not $names.ContainsKey($m)) { Fail ('группа ссылается на неизвестный прокси: ' + $m) } }
    $names[$g.name] = $true
}
foreach ($rule in @($c.rules)) {
    if ($rule -notmatch '^(PROCESS-NAME,[^,]+,([A-Za-z0-9_.-]+)|MATCH,out)$') { Fail ('недопустимое правило: ' + $rule) }
    if ($Matches[2] -and -not $names.ContainsKey($Matches[2])) { Fail ('правило ссылается на неизвестный прокси: ' + $rule) }
}
$egress = [string]$r.egress
if ($egress -match '[\*\?\[\]]' -or ($egress -and -not (Get-NetAdapter -Name $egress -ErrorAction SilentlyContinue))) { $egress = '' }
& (Join-Path $here 'helper.ps1') -Exe (Join-Path $here 'mihomo.exe') -Dir $here -InDir $in -ParentPid $procId -Egress $egress -TunName 'v2s-apps'
"""

SETUP_PS1 = r"""param([string]$Src, [string]$Result, [switch]$Remove)
# Установка (или удаление) задачи vless2socks AppTun; запускается один раз через UAC.
$ErrorActionPreference = 'Stop'
$d = Join-Path $env:ProgramData 'vless2socks\app-tun'
try {
    if ($Remove) {
        Unregister-ScheduledTask -TaskPath '\vless2socks\' -TaskName 'AppTun' -Confirm:$false -ErrorAction SilentlyContinue
        if (Test-Path $d) { Remove-Item -Recurse -Force $d }
        'ok' | Set-Content -Encoding UTF8 $Result
        exit 0
    }
    New-Item -ItemType Directory -Force -Path $d | Out-Null
    & icacls.exe $d /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' '*S-1-5-11:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw ('icacls: код ' + $LASTEXITCODE) }
    # Сначала mihomo.exe: его держит работающий TUN. Не заменился - скрипты остаются прежними, в паре со старым exe.
    try { Copy-Item -Force (Join-Path $Src 'mihomo.exe') (Join-Path $d 'mihomo.exe') -ErrorAction Stop }
    catch { throw ('не удалось заменить mihomo.exe - похоже, TUN ещё работает. Выключите его и повторите установку (' + $_.Exception.Message + ')') }
    foreach ($f in 'helper.ps1', 'task.ps1') { Copy-Item -Force (Join-Path $Src $f) (Join-Path $d $f) }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + (Join-Path $d 'task.ps1') + '"')
    $p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
    $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'AppTun' -TaskPath '\vless2socks\' -Action $a -Principal $p -Settings $s -Force | Out-Null
    'ok' | Set-Content -Encoding UTF8 $Result
} catch {
    ('error: ' + $_.Exception.Message) | Set-Content -Encoding UTF8 $Result
}
"""


def secure_dir() -> Path:
    return Path(os.environ.get("ProgramData") or r"C:\ProgramData") / "vless2socks" / "app-tun"


def request_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "vless2socks" / "app-tun"


def _schtasks(*args: str, timeout: float = 15.0) -> int:
    try:
        return subprocess.run(["schtasks", *args], capture_output=True, timeout=timeout, **no_window_kwargs()).returncode
    except (OSError, subprocess.SubprocessError):
        return -1


def _same_mihomo(installed: Path) -> bool:
    """Копия в защищённой папке равна mihomo программы; своего mihomo нет (не скачан) - сравнивать не с чем."""
    from .amneziawg import find_mihomo
    exe = find_mihomo()
    return exe is None or filecmp.cmp(exe, installed, shallow=False)


def task_state() -> str:
    """"ok" | "mihomo_old" (скрипты те же, а mihomo в защищённой папке другой: задача рабочая, окно предлагает обновить)
    | "outdated" (скрипты другой версии: задачей пользоваться нельзя) | "missing" (нет задачи или папки)."""
    if sys.platform != "win32":
        return "missing"
    d = secure_dir()
    if not all((d / f).exists() for f in ("task.ps1", "helper.ps1", "mihomo.exe")):
        return "missing"
    if _schtasks("/Query", "/TN", TASK_NAME) != 0:
        return "missing"
    try:
        same = ((d / "task.ps1").read_text(encoding="utf-8-sig") == TASK_PS1
                and (d / "helper.ps1").read_text(encoding="utf-8-sig") == HELPER_PS1)
    except OSError:
        same = False
    if not same:
        return "outdated"
    try:
        return "ok" if _same_mihomo(d / "mihomo.exe") else "mihomo_old"
    except OSError:
        return "mihomo_old"                      # сравнить не вышло, но копия на месте: задача рабочая


def _run_setup(remove: bool, timeout: float = 120.0) -> None:
    """Скрипт установки через UAC (runas); ответ - в файле result.txt."""
    if sys.platform != "win32":
        raise AppTunError("TUN для приложений сделан только для Windows")
    src = APP_DIR / "runtime" / "app-tun-setup"
    src.mkdir(parents=True, exist_ok=True)
    if not remove:
        from .amneziawg import AmneziaWGError, ensure_mihomo
        try:
            exe = ensure_mihomo()
        except AmneziaWGError as exc:
            raise AppTunError(str(exc)) from None
        import shutil
        shutil.copy2(exe, src / "mihomo.exe")
        (src / "helper.ps1").write_text(HELPER_PS1, encoding="utf-8-sig")
        (src / "task.ps1").write_text(TASK_PS1, encoding="utf-8-sig")
    setup = src / "setup.ps1"
    setup.write_text(SETUP_PS1, encoding="utf-8-sig")
    result = src / "result.txt"
    try:
        result.unlink()
    except OSError:
        pass
    args = (f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{setup}" '
            f'-Src "{src}" -Result "{result}"' + (" -Remove" if remove else ""))
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, str(src), 0)
    if rc <= 32:
        if rc == 5:
            raise AppTunError("запрос прав администратора (UAC) отклонён")
        raise AppTunError(f"не удалось запустить установку задачи (код {rc})")
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            text = result.read_text(encoding="utf-8-sig").strip()
        except OSError:
            text = ""
        if text:
            if text != "ok":
                raise AppTunError(text.removeprefix("error: "))
            return
        time.sleep(0.5)
    raise AppTunError(f"установка задачи не ответила за {int(timeout)} с")


def install_task() -> None:
    """Один раз через UAC: защищённая папка со скриптами и mihomo + задача \\vless2socks\\AppTun (наивысшие права)."""
    _run_setup(remove=False)


def uninstall_task() -> None:
    _run_setup(remove=True)


@dataclass
class TunStatus:
    state: str = "stopped"  # running | starting | stopped
    msg: str = ""
    pid: int = 0
    rules: list[dict] = field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.state == "running"


class AppTunManager:
    """Один TUN на всё приложение: правила всех прокси собираются в один конфиг mihomo."""

    def __init__(self, base_dir: Path | None = None, exe: str = "", use_task: bool = False,
                 in_dir: Path | None = None):
        """use_task: TUN поднимает задача планировщика (без UAC): статус и лог - в secure_dir(), config.yaml,
        request.json и stop - в request_dir(). Иначе (UAC на каждый запуск) всё в одной папке base_dir."""
        self.use_task = use_task
        if use_task:
            self.dir = Path(base_dir or secure_dir())
            self.in_dir = Path(in_dir or request_dir())
        else:
            self.dir = Path(base_dir or (APP_DIR / "runtime" / "app-tun"))
            self.in_dir = Path(in_dir or self.dir)
        self.exe = exe
        self._starting_since = 0.0
        self.rules: list[AppRule] = []
        self.egress = ""

    # ── состояние ──
    def status(self) -> TunStatus:
        path = self.dir / "status.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        ts = float(data.get("ts") or 0) / 1000
        st = TunStatus(state=str(data.get("state") or "stopped"), msg=str(data.get("msg") or ""),
                       pid=int(data.get("pid") or 0))
        if st.state == "running" and time.time() - ts > HEARTBEAT_STALE:
            st = TunStatus("stopped", "помощник TUN не отвечает")
        elif st.state == "starting" and time.time() - ts > STARTING_STALE:
            # the helper writes "starting" every second too; one killed mid-start (sleep, a crash) left this file
            # for good and every later start waited for it to go out ("прежний TUN ещё не погас") - live 11.11.2026
            st = TunStatus("stopped", "помощник TUN не отвечает (запуск прервался)")
        if st.state != "running" and self._starting_since and ts < self._starting_since:
            # Свежего статуса ещё нет: пользователь отвечает на UAC или mihomo поднимает адаптер
            if time.time() - self._starting_since < 30:
                st = TunStatus("starting", "ждём запуска задачи TUN" if self.use_task
                               else "ждём подтверждения UAC и запуска TUN")
            else:
                st = TunStatus("stopped", "TUN не запустился за 30 с (UAC не подтверждён?)")
        st.rules = [{"apps": r.apps, "port": r.port, "label": r.label} for r in self.rules]
        return st

    # ── запуск ──
    def start(self, rules: list[AppRule]) -> None:
        """Включить TUN с правилами `rules` (один запрос UAC). Если уже работает - перезапустить."""
        rules = [r for r in rules if parse_apps(r.apps)]
        if not rules:
            raise AppTunError("не указано ни одной программы")
        if sys.platform != "win32":
            raise AppTunError("TUN для приложений сделан только для Windows")
        if self.use_task:
            self._start_task(rules)
            return
        from .amneziawg import AmneziaWGError, ensure_mihomo
        try:
            exe = Path(self.exe) if self.exe else ensure_mihomo()
        except AmneziaWGError as exc:
            raise AppTunError(str(exc)) from None
        if self.status().state in ("running", "starting"):
            self.stop(wait=8.0)

        self.egress = previous_egress()
        self.rules = rules
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "config.yaml").write_text(
            json.dumps(build_tun_config(rules, self.egress), ensure_ascii=False, indent=1), encoding="utf-8")
        helper = self.dir / "helper.ps1"
        # BOM: Windows PowerShell 5.1 без него читает скрипт в ANSI и портит кириллицу
        helper.write_text(HELPER_PS1, encoding="utf-8-sig")
        for name in ("stop", "status.json"):
            try:
                (self.dir / name).unlink()
            except OSError:
                pass

        args = (f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{helper}" '
                f'-Exe "{exe}" -Dir "{self.dir}" -ParentPid {os.getpid()} -Egress "{self.egress}" -TunName {TUN_NAME}')
        log.info("TUN для приложений: %s; прочий трафик через %s",
                 "; ".join(f"{','.join(parse_apps(r.apps))} -> {r.host}:{r.port}" for r in rules),
                 self.egress or "автовыбор интерфейса")
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, str(self.dir), 0)
        if rc <= 32:
            self._starting_since = 0.0
            if rc == 5:
                raise AppTunError("запрос прав администратора (UAC) отклонён — без них TUN не создать")
            raise AppTunError(f"не удалось запустить помощник TUN (код {rc})")
        self._starting_since = time.time()

    def _start_task(self, rules: list[AppRule]) -> None:
        """Подъём через задачу планировщика: config.yaml и request.json в request_dir(), затем schtasks /Run."""
        state = task_state()
        if state not in TASK_USABLE:
            raise AppTunError("задача планировщика для TUN не установлена" if state == "missing"
                              else "задача планировщика для TUN устарела - переустановите её в моде «Приложения»")
        if self.status().state in ("running", "starting"):
            self.stop(wait=8.0)
            if self.status().state in ("running", "starting"):
                # задача стоит с IgnoreNew: /Run при живом помощнике молча ничего не сделает
                raise AppTunError("прежний TUN ещё не погас - повторю позже")
        self.egress = previous_egress()
        self.rules = rules
        self.in_dir.mkdir(parents=True, exist_ok=True)
        (self.in_dir / "config.yaml").write_text(
            json.dumps(build_tun_config(rules, self.egress), ensure_ascii=False, indent=1), encoding="utf-8")
        (self.in_dir / "request.json").write_text(
            json.dumps({"pid": os.getpid(), "egress": self.egress}), encoding="utf-8")
        try:
            (self.in_dir / "stop").unlink()
        except OSError:
            pass
        log.info("TUN для приложений (задача): %s; прочий трафик через %s",
                 "; ".join(f"{','.join(parse_apps(r.apps))} -> {r.target}" for r in rules), self.egress or "авто")
        self._starting_since = time.time()
        if _schtasks("/Run", "/TN", TASK_NAME) != 0:
            self._starting_since = 0.0
            raise AppTunError("задача планировщика не запустилась (schtasks /Run)")

    def wait_started(self, timeout: float = 30.0) -> TunStatus:
        """Дождаться, пока TUN заработает или помощник сообщит об ошибке."""
        deadline = time.time() + timeout
        st = self.status()
        while time.time() < deadline:
            st = self.status()
            if st.state != "starting":
                break
            time.sleep(0.5)
        if st.state == "running":
            self._starting_since = 0.0
        return st

    def stop(self, wait: float = 8.0) -> None:
        """Попросить помощника погасить TUN (он с правами администратора, сами процесс не убьём)."""
        self._starting_since = 0.0
        if self.status().state not in ("running", "starting"):
            return
        self.in_dir.mkdir(parents=True, exist_ok=True)
        (self.in_dir / "stop").write_text("stop", encoding="utf-8")
        deadline = time.time() + wait
        while time.time() < deadline and self.status().state == "running":
            time.sleep(0.3)

    def log_tail(self, n: int = 15) -> list[str]:
        try:
            lines = (self.dir / "mihomo.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return lines[-n:]

    def traffic_report(self, port: int, last: int = 12, name: str = "") -> "TrafficReport":
        """Что TUN отправил в прокси на `port` (или в группу `name`, "app-discord1"): строки лога mihomo
        "... using socks-<port>" / "... using app-discord1[socks-1309]"."""
        try:
            with open(self.dir / "mihomo.log", "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 1_000_000))  # хвост: каждое соединение - строка, лог растёт
                text = f.read().decode("utf-8", "replace")
        except OSError:
            text = ""
        return parse_traffic(text, name or f"socks-{port}", last=last)


@dataclass
class TrafficReport:
    tcp: int = 0
    udp: int = 0
    other: int = 0          # соединения этих же программ, ушедшие НЕ в прокси (не должно быть)
    recent: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.tcp + self.udp


def parse_traffic(text: str, proxy_name: str, last: int = 12) -> TrafficReport:
    """Разбор строк mihomo вида
    ``[UDP] 172.19.0.1:5000(Discord.exe) --> 1.2.3.4:50001 match ProcessName(Discord.exe) using socks-1309``."""
    rep = TrafficReport()
    for line in text.splitlines():
        if " --> " not in line or " match " not in line:
            continue
        msg = line.split('msg="', 1)[-1].rstrip('"')
        tail = msg.rstrip()
        if tail.endswith(f"using {proxy_name}") or f"using {proxy_name}[" in tail:
            if msg.startswith("[UDP]"):
                rep.udp += 1
            else:
                rep.tcp += 1
            rep.recent.append(_short(line, msg, proxy_name))
        elif "ProcessName(" in msg and " using " in msg and not msg.rstrip().endswith(f"using {OUT_TAG}"):
            rep.other += 1
    rep.recent = rep.recent[-last:]
    return rep


def _short(line: str, msg: str, proxy_name: str) -> str:
    """'19:53:24 [UDP] Discord.exe -> 1.2.3.4:50001'"""
    hhmmss = ""
    if 'time="' in line and "T" in line:
        hhmmss = line.split("T", 1)[1][:8]
    net = msg[:5]
    src, _, rest = msg[6:].partition(" --> ")
    app = src[src.find("(") + 1:src.find(")")] if "(" in src else ""
    dst = rest.split(" match ", 1)[0]
    return f"{hhmmss} {net} {app} -> {dst}".strip()


_manager: Optional[AppTunManager] = None


def manager() -> AppTunManager:
    """Общий на процесс менеджер (GUI)."""
    global _manager
    if _manager is None:
        _manager = AppTunManager()
    return _manager
