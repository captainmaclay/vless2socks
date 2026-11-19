param([string]$Exe, [string]$Dir, [int]$ParentPid, [string]$Egress, [string]$TunName = 'v2s-apps', [string]$InDir = '')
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
# CPU: the log of mihomo (level info) grows with every connection; only the bytes added since the last call are read
$script:logPos = 0
$script:lastErr = ''
function TunError() {
    try { $fs = [IO.File]::Open($log, 'Open', 'Read', 'ReadWrite, Delete') } catch { $fs = $null }
    if ($fs) {
        try {
            $len = $fs.Length
            if ($len -lt $script:logPos) { $script:logPos = 0 }
            if ($len -gt $script:logPos) {
                $fs.Position = $script:logPos
                $buf = New-Object byte[] ($len - $script:logPos)
                $read = $fs.Read($buf, 0, $buf.Length)
                $cut = if ($read -gt 0) { [Array]::LastIndexOf($buf, [byte]10, $read - 1) } else { -1 }
                if ($cut -ge 0) {
                    $script:logPos += $cut + 1
                    foreach ($l in ([Text.Encoding]::UTF8.GetString($buf, 0, $cut + 1) -split "`n")) {
                        if ($l -match 'level=(error|fatal)') { $script:lastErr = $l.TrimEnd() }
                    }
                }
            }
        } catch { } finally { $fs.Close() }
    }
    $line = $script:lastErr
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
        $p.WaitForExit(1000) | Out-Null          # wakes at once when mihomo exits, else a 1 s heartbeat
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
