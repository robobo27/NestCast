# Requires Administrator privileges to configure Windows portproxy and Firewall rules.
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Please run this script from an Administrator PowerShell window."
    exit 1
}

$wslIpRaw = (wsl -e bash -c "hostname -I" 2>$null)
if (-not $wslIpRaw) {
    Write-Error "Could not query WSL IP. Ensure WSL is running."
    exit 1
}
$wslIp = ($wslIpRaw.Trim() -split '\s+')[0]
if (-not ($wslIp -match '^\d+\.\d+\.\d+\.\d+$')) {
    Write-Error "Unexpected WSL IP address: '$wslIp'"
    exit 1
}

Write-Host "Detected WSL 2 IP: $wslIp" -ForegroundColor Cyan

# Forward Windows host ports -> WSL ports for NestCast
$forwards = @(
    @{ ListenPort = 8765; ConnectPort = 8765; Name = "NestCast Shell & API" },
    @{ ListenPort = 8766; ConnectPort = 8766; Name = "NestCast Recipes Proxy" }
)

foreach ($f in $forwards) {
    netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$($f.ListenPort) 2>$null | Out-Null
    netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=$($f.ListenPort) connectaddress=$wslIp connectport=$($f.ConnectPort) | Out-Null
    Write-Host ("  Forwarded 0.0.0.0:{0} -> {1}:{2} ({3})" -f $f.ListenPort, $wslIp, $f.ConnectPort, $f.Name) -ForegroundColor Green
}

# Allow Private-network inbound traffic only (never Public)
$ruleName = "NestCast (WSL LAN)"
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule `
    -DisplayName $ruleName `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort 8765,8766 `
    -Profile Private | Out-Null

Write-Host "`nWindows Firewall rule '$ruleName' updated (Private profile only)." -ForegroundColor Green

Write-Host "`nActive portproxy rules:" -ForegroundColor Cyan
netsh interface portproxy show v4tov4
