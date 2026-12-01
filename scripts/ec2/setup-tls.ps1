# Turn on TLS for the game port on the EC2 host (S-056). Run once after deploy.ps1 has uploaded code
# that knows "main.py host --tls-cert --tls-key". Safe to run again: an existing key is reused.
#
# What it does
#   1. On the server, makes a self-signed certificate and private key in ~/tank/data/tls/ (openssl, EC P-256,
#      10 years) unless they already exist. The private key never leaves the server and is never committed.
#      data/ survives deploys (deploy.ps1 only unpacks code over ~/tank).
#   2. Adds a systemd drop-in so tank-host starts with --tls-cert/--tls-key, then restarts it.
#   3. Copies the PUBLIC certificate to net/server_cert.pem. Commit that file and rebuild the exe:
#      the client trusts only this certificate (pinning, net/tls.py).
#
# Usage (PowerShell, repo root):
#   powershell -ExecutionPolicy Bypass -File scripts\ec2\setup-tls.ps1 -Ip unicustank.duckdns.org
# -Renew : make a new key and certificate (old exes stop connecting to EC2 until rebuilt)
# ASCII only on purpose: PowerShell 5.1 breaks Korean literals in scripts.
param(
    [Parameter(Mandatory = $true)][string]$Ip,
    [string]$Key = "C:\keys\tank-key.pem",
    [string]$Name = "unicustank.duckdns.org",
    [switch]$Renew
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $repo

if (-not (Test-Path $Key)) { throw "Key file not found: $Key" }
icacls $Key /inheritance:r /grant:r "$($env:USERNAME):R" | Out-Null
$sshOpts = @("-i", $Key, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15")

$renewFlag = if ($Renew) { "1" } else { "0" }
# Remote bash script (backtick-dollar keeps $D for bash; $Name and $renewFlag are filled in here)
$remote = @"
set -e
D=/home/ubuntu/tank/data/tls
mkdir -p `$D && chmod 700 `$D
if [ "$renewFlag" = "1" ] || [ ! -f `$D/server.key ] || [ ! -f `$D/server.crt ]; then
  umask 077
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj "/CN=$Name" -addext "subjectAltName=DNS:$Name" -keyout `$D/server.key -out `$D/server.crt 2>/dev/null
  chmod 600 `$D/server.key && chmod 644 `$D/server.crt
  echo "new certificate made"
else
  echo "existing certificate kept"
fi
sudo mkdir -p /etc/systemd/system/tank-host.service.d
printf '%s\n' '[Service]' 'ExecStart=' 'ExecStart=/home/ubuntu/tank/.venv/bin/python -X utf8 -I main.py host --port 7777 --db data/tank.db --keep --tls-cert data/tls/server.crt --tls-key data/tls/server.key' | sudo tee /etc/systemd/system/tank-host.service.d/tls.conf >/dev/null
sudo systemctl daemon-reload
sudo systemctl restart tank-host
sleep 2
systemctl is-active tank-host
openssl x509 -in `$D/server.crt -noout -fingerprint -sha256
"@
# Send it base64-encoded: PowerShell 5.1 mangles double quotes and newlines in native command arguments
$remote = $remote -replace "`r", ""
$b64 = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($remote))
ssh @sshOpts "ubuntu@$Ip" "echo $b64 | base64 -d | bash"
if ($LASTEXITCODE -ne 0) { throw "remote TLS setup failed (check: ssh ... journalctl -u tank-host -n 50)" }

# Bring back only the public certificate
scp @sshOpts "ubuntu@${Ip}:/home/ubuntu/tank/data/tls/server.crt" (Join-Path $repo "net\server_cert.pem")
if ($LASTEXITCODE -ne 0) { throw "scp of the certificate failed" }
Write-Host "net\server_cert.pem updated. Commit it and rebuild the exe (python -X utf8 tools/build_exe.py)."

python -X utf8 -I main.py ping $Ip --port 7777 --count 5
