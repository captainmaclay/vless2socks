param([string]$Src, [string]$Result, [switch]$Remove)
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
    foreach ($f in 'helper.ps1', 'task.ps1', 'mihomo.exe') { Copy-Item -Force (Join-Path $Src $f) (Join-Path $d $f) }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + (Join-Path $d 'task.ps1') + '"')
    $p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
    $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'AppTun' -TaskPath '\vless2socks\' -Action $a -Principal $p -Settings $s -Force | Out-Null
    'ok' | Set-Content -Encoding UTF8 $Result
} catch {
    ('error: ' + $_.Exception.Message) | Set-Content -Encoding UTF8 $Result
}
