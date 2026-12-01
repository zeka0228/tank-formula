# One-time: make the EC2 host register its public IP at DuckDNS on every boot (S-053).
# Usage (PowerShell, repo root, instance running):
#   powershell -ExecutionPolicy Bypass -File scripts\ec2\setup-duckdns.ps1 -Ip <current public IP> -Domain tank-formula
# The DuckDNS token is asked interactively (hidden) and goes only to /etc/duckdns.env on the server
# (root-only). It is never written to the repo, server.json or this console.
# ASCII only on purpose: PowerShell 5.1 breaks Korean literals in scripts.
param(
    [Parameter(Mandatory = $true)][string]$Ip,
    [Parameter(Mandatory = $true)][string]$Domain,   # name only, without .duckdns.org
    [string]$Key = "C:\keys\tank-key.pem"
)
$ErrorActionPreference = "Stop"
$Domain = $Domain -replace '\.duckdns\.org$', ''
$here = $PSScriptRoot
$sshOpts = @("-i", $Key, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15")

$secure = Read-Host "DuckDNS token (hidden)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if ($token -notmatch '^[0-9a-fA-F-]{36}$') { throw "That does not look like a DuckDNS token (36 chars, hex and dashes)." }

scp @sshOpts (Join-Path $here "duckdns-update.sh") (Join-Path $here "duckdns.service") (Join-Path $here "duckdns.timer") "ubuntu@${Ip}:/tmp/"
if ($LASTEXITCODE -ne 0) { throw "scp failed" }

# Token goes through stdin, not the command line
$envText = "DUCKDNS_DOMAIN=$Domain`nDUCKDNS_TOKEN=$token`n"
$remote = "tr -d '\r' | sudo install -m 600 -o root -g root /dev/stdin /etc/duckdns.env && " +
          "sudo install -m 755 /tmp/duckdns-update.sh /usr/local/bin/duckdns-update.sh && " +
          "sudo install -m 644 /tmp/duckdns.service /tmp/duckdns.timer /etc/systemd/system/ && " +
          "sudo sed -i 's/\r$//' /usr/local/bin/duckdns-update.sh /etc/systemd/system/duckdns.service /etc/systemd/system/duckdns.timer && " +
          "sudo systemctl daemon-reload && sudo systemctl enable --now duckdns.timer && " +
          "sudo systemctl start duckdns.service && journalctl -u duckdns -n 3 --no-pager"
$envText | ssh @sshOpts "ubuntu@$Ip" $remote
$token = $null
if ($LASTEXITCODE -ne 0) { throw "remote setup failed" }

Start-Sleep -Seconds 5
$name = "$Domain.duckdns.org"
Write-Host "DNS check: $name"
Resolve-DnsName $name -Type A -DnsOnly -ErrorAction SilentlyContinue | Select-Object Name, IPAddress
Write-Host "Set server.json ec2_host to $name, then: python -X utf8 -I main.py ping $name --port 7777"
