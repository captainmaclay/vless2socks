# vless2socks AppTun: запускается задачей планировщика с наивысшими правами (без UAC).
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
