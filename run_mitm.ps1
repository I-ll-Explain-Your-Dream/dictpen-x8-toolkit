param(
    [string]$GatewayIp = ""
)

$ErrorActionPreference = "Continue"
$dir = $PSScriptRoot
$log = Join-Path $dir "run.log"
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$MB = "# pen-x8 begin"
$ME = "# pen-x8 end"
$utf8 = New-Object System.Text.UTF8Encoding($false)

$py = $null
$cands = @()
$gc = Get-Command python.exe -ErrorAction SilentlyContinue
if ($gc) { $cands += $gc.Source }
$cands += "C:\Python314\python.exe"
$cands += "C:\Python313\python.exe"
$cands += "C:\Python312\python.exe"
$cands += "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
$cands += "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$cands += "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe"
foreach ($c in $cands) { if ($c -and (Test-Path $c)) { $py = $c; break } }

function Write-Log($m) {
    $ts = Get-Date -Format "HH:mm:ss"
    "$ts $m" | Add-Content -Path $log -Encoding utf8
    Write-Host $m
}

function Write-HostsFile($lines) {
    $tmp = Join-Path $dir "hosts.new.tmp"
    [System.IO.File]::WriteAllLines($tmp, [string[]]$lines, $utf8)
    Copy-Item -Path $tmp -Destination $hosts -Force
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
}

function Remove-HostsBlock {
    $lines = @(Get-Content -Path $hosts -ErrorAction SilentlyContinue)
    if ($lines.Count -eq 0) {
        $lines = @("# hosts file restored", "127.0.0.1 localhost", "::1 localhost")
    }
    $out = New-Object System.Collections.Generic.List[string]
    $skip = $false
    foreach ($l in $lines) {
        $t = "$l".Trim()
        if ($t -eq $MB) { $skip = $true; continue }
        if ($t -eq $ME) { $skip = $false; continue }
        if (-not $skip) { $out.Add("$l") }
    }
    Write-HostsFile $out
}

function Resolve-A($name) {
    try {
        $r = Resolve-DnsName -Name $name -Server 223.5.5.5 -Type A -ErrorAction Stop
        return @($r | Where-Object { $_.IPAddress } | Select-Object -ExpandProperty IPAddress -Unique)
    } catch { return @() }
}

function Get-HotspotIp {
    if ($GatewayIp) {
        if (Get-NetIPAddress -IPAddress $GatewayIp -AddressFamily IPv4 -ErrorAction SilentlyContinue) { return $GatewayIp }
        Write-Log "WARN: -GatewayIp $GatewayIp is not on any local adapter"
    }
    # ICS stores its private-side address here and updates it when the subnet changes
    $k = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters' -ErrorAction SilentlyContinue
    foreach ($c in @($k.ScopeAddress, $k.ScopeAddressBackup)) {
        if ($c -and (Get-NetIPAddress -IPAddress $c -AddressFamily IPv4 -ErrorAction SilentlyContinue)) { return $c }
    }
    # fallback: Wi-Fi Direct / mobile hotspot virtual adapter
    $adapters = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.InterfaceDescription -like '*Wi-Fi Direct*' -and $_.Status -eq 'Up' }
    foreach ($ad in $adapters) {
        $ip = (Get-NetIPAddress -InterfaceIndex $ad.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress
        if ($ip) { return $ip }
    }
    return $null
}

"=== start $(Get-Date -Format o) ===" | Set-Content -Path $log -Encoding utf8

# first run: create config.json / targets.json from the shipped examples
foreach ($pair in @(@("config.example.json", "config.json"), @("targets.example.json", "targets.json"))) {
    $example = Join-Path $dir $pair[0]
    $target = Join-Path $dir $pair[1]
    if (-not (Test-Path $target) -and (Test-Path $example)) {
        Copy-Item $example $target -Force
        Write-Log "created $($pair[1]) (edit it if needed)"
    }
}

$cfgPath = Join-Path $dir "config.json"
try {
    $cfgText = [System.IO.File]::ReadAllText($cfgPath, [System.Text.Encoding]::UTF8)
    if ($cfgText -match '"api_key"\s*:\s*""') {
        Write-Log "提示：config.json 里 api_key 为空 —— AI 接管关闭，视频替换仍然可用"
    }
} catch { }

$targetsFile = Join-Path $dir "targets.json"
if (-not (Test-Path $targetsFile)) { $targetsFile = Join-Path $dir "targets.example.json" }
$targets = Get-Content -Path $targetsFile -Raw -Encoding UTF8 | ConvertFrom-Json
$aiHosts = @($targets.ai_hosts)
$cdnHosts = @($targets.cdn_hosts)

if (-not (Test-Path $py)) {
    Write-Log "ERROR: python not found at $py"
    Read-Host "Press Enter to close" | Out-Null
    return
}

Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*run_mitm.ps1*' -and $_.ProcessId -ne $PID } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 400

try {
    Remove-HostsBlock
    Write-Log "hosts cleaned"
}
catch {
    Write-Log "ERROR cleaning hosts: $_"
    Read-Host "Press Enter to close" | Out-Null
    return
}

$gatewayIp = Get-HotspotIp
if (-not $gatewayIp) {
    Write-Log "ERROR: cannot detect the mobile hotspot address."
    Write-Log "Run with:  .\run_mitm.ps1 -GatewayIp 192.168.x.1"
    Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias, IPAddress | Format-Table -AutoSize | Out-String | Write-Host
    Read-Host "Press Enter to close" | Out-Null
    return
}
Write-Log "hotspot = $gatewayIp"

$ifIdx = (Get-NetIPAddress -IPAddress $gatewayIp -AddressFamily IPv4 -ErrorAction SilentlyContinue).InterfaceIndex
if (-not $ifIdx) {
    Write-Log "ERROR: hotspot adapter not found ($gatewayIp)"
    Read-Host "Press Enter to close" | Out-Null
    return
}

$map = @{}
foreach ($h in $aiHosts) {
    $ips = Resolve-A $h
    if ($ips.Count -gt 0) { $map[$h] = $ips[0]; Write-Log "resolve $h -> $($ips[0])" }
    else { Write-Log "WARN cannot resolve $h" }
}
if ($map.Count -eq 0) {
    Write-Log "ERROR: no host resolved, abort"
    Read-Host "Press Enter to close" | Out-Null
    return
}
$map | ConvertTo-Json | Set-Content -Path (Join-Path $dir "hosts.json") -Encoding ascii

$addedIps = @()
$proc = $null
try {
    $block = @($MB)
    foreach ($h in $map.Keys) { $block += "$gatewayIp $h" }
    $block += $ME
    [System.IO.File]::AppendAllText($hosts, "`r`n" + (($block -join "`r`n")) + "`r`n", $utf8)
    Write-Log "hosts updated"

    foreach ($h in $cdnHosts) {
        foreach ($ip in (Resolve-A $h)) {
            Remove-NetIPAddress -InterfaceIndex $ifIdx -IPAddress $ip -Confirm:$false -ErrorAction SilentlyContinue
            New-NetIPAddress -InterfaceIndex $ifIdx -IPAddress $ip -PrefixLength 32 -ErrorAction Stop | Out-Null
            $addedIps += $ip
            Write-Log "alias $ip"
        }
    }

    ipconfig /flushdns | Out-Null
    Start-Sleep -Seconds 1
    foreach ($h in $aiHosts + $cdnHosts) {
        try {
            $v = Resolve-DnsName -Name $h -Server $gatewayIp -Type A -DnsOnly -ErrorAction Stop |
                 Where-Object { $_.IPAddress } | Select-Object -ExpandProperty IPAddress -First 1
        } catch { $v = "ERR" }
        Write-Log "ics-dns $h -> $v"
    }

    Remove-NetFirewallRule -DisplayName "pen-x8" -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName "pen-x8" -Direction Inbound -Protocol TCP -LocalPort 443 -Action Allow | Out-Null
    Write-Log "firewall rule added"

    $proc = Start-Process -FilePath $py -ArgumentList "`"$dir\mitm.py`" 443" -PassThru -WindowStyle Hidden
    Write-Log "mitm pid=$($proc.Id)"
    Start-Sleep -Seconds 2
    if ($proc.HasExited) {
        Write-Log "ERROR: mitm exited immediately, see mitm.log"
        return
    }

    Write-Log "running (no time limit) - close window or run stop.cmd"

    $devFile = Join-Path $dir "device.json"
    if (-not (Test-Path $devFile)) {
        Write-Log "首次运行：请在设备上向小P提一个问题，用于记录设备信息（型号 / SN / 屏幕）"
        for ($i = 0; $i -lt 90; $i++) {
            if (Test-Path $devFile) { break }
            Start-Sleep -Seconds 2
        }
        if (Test-Path $devFile) {
            Write-Log ("device profile: " + ((Get-Content -Path $devFile -Raw -Encoding UTF8) -replace "\s+", " "))
            Write-Log "reloading mitm to apply device profile"
            if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
            Start-Sleep -Milliseconds 600
            $proc = Start-Process -FilePath $py -ArgumentList "`"$dir\mitm.py`" 443" -PassThru -WindowStyle Hidden
            Write-Log "mitm pid=$($proc.Id)"
            Start-Sleep -Seconds 2
            if ($proc.HasExited) {
                Write-Log "ERROR: mitm exited after reload, see mitm.log"
                return
            }
            Write-Log "mitm reloaded with device profile"
        } else {
            Write-Log "还没采集到，继续用设备即可，第一次 AI 请求时会自动记录"
        }
    }

    Wait-Process -Id $proc.Id
    Write-Log "mitm exited"
}
catch {
    Write-Log "ERROR: $_"
}
finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Remove-NetFirewallRule -DisplayName "pen-x8" -ErrorAction SilentlyContinue
    try { Remove-HostsBlock } catch { Write-Log "restore hosts failed: $_" }
    foreach ($ip in $addedIps) {
        Remove-NetIPAddress -InterfaceIndex $ifIdx -IPAddress $ip -Confirm:$false -ErrorAction SilentlyContinue
    }
    ipconfig /flushdns | Out-Null
    Write-Log "restored"
}
