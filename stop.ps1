$ErrorActionPreference = "Continue"
$dir = $PSScriptRoot
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$MB = "# pen-x8 begin"
$ME = "# pen-x8 end"
$utf8 = New-Object System.Text.UTF8Encoding($false)

$targetsFile = Join-Path $dir "targets.json"
if (-not (Test-Path $targetsFile)) { $targetsFile = Join-Path $dir "targets.example.json" }
$targets = Get-Content $targetsFile -Raw | ConvertFrom-Json
$cdnHosts = @($targets.cdn_hosts)

Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Remove-NetFirewallRule -DisplayName "pen-x8" -ErrorAction SilentlyContinue

$lines = @(Get-Content -Path $hosts -ErrorAction SilentlyContinue)
$out = New-Object System.Collections.Generic.List[string]
$skip = $false
foreach ($l in $lines) {
    $t = "$l".Trim()
    if ($t -eq $MB) { $skip = $true; continue }
    if ($t -eq $ME) { $skip = $false; continue }
    if (-not $skip) { $out.Add("$l") }
}
if ($out.Count -eq 0) { $out.Add("127.0.0.1 localhost"); $out.Add("::1 localhost") }
$tmp = Join-Path $dir "hosts.new.tmp"
[System.IO.File]::WriteAllLines($tmp, [string[]]$out, $utf8)
Copy-Item -Path $tmp -Destination $hosts -Force
Remove-Item $tmp -Force -ErrorAction SilentlyContinue

$gatewayIp = $null
$k = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters' -ErrorAction SilentlyContinue
foreach ($c in @($k.ScopeAddress, $k.ScopeAddressBackup)) {
    if ($c -and (Get-NetIPAddress -IPAddress $c -AddressFamily IPv4 -ErrorAction SilentlyContinue)) { $gatewayIp = $c; break }
}
if (-not $gatewayIp) {
    $a = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -like '192.168.137.*' } | Select-Object -First 1
    if ($a) { $gatewayIp = $a.IPAddress }
}
$ifIdx = 0
if ($gatewayIp) { $ifIdx = (Get-NetIPAddress -IPAddress $gatewayIp -AddressFamily IPv4 -ErrorAction SilentlyContinue).InterfaceIndex }
if ($ifIdx) {
    foreach ($h in $cdnHosts) {
        try {
            $r = Resolve-DnsName -Name $h -Server 223.5.5.5 -Type A -ErrorAction Stop
            foreach ($ip in @($r | Where-Object { $_.IPAddress } | Select-Object -ExpandProperty IPAddress -Unique)) {
                Remove-NetIPAddress -InterfaceIndex $ifIdx -IPAddress $ip -Confirm:$false -ErrorAction SilentlyContinue
                Write-Host "removed alias $ip"
            }
        } catch { }
    }
}
ipconfig /flushdns | Out-Null
Write-Host "restored"
