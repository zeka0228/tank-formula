# Upload the current main branch to the EC2 host and restart the game service.
# Uploads origin/main by default (what is merged on GitHub), not local edits.
# Usage (PowerShell, repo root):
#   powershell -ExecutionPolicy Bypass -File scripts\ec2\deploy.ps1 -Ip 3.35.10.20 -Key C:\keys\tank-key.pem
# -NoUpload : only write server.json (use after starting a stopped instance; its public IP changes)
# -Ip may also be the DuckDNS name once setup-duckdns.ps1 has run; then server.json is left as is.
# ASCII only on purpose: PowerShell 5.1 breaks Korean literals in scripts.
param(
    [Parameter(Mandatory = $true)][string]$Ip,
    [string]$Key = "C:\keys\tank-key.pem",
    [string]$Ref = "origin/main",
    [switch]$NoUpload
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $repo

if (-not $NoUpload) {
    if (-not (Test-Path $Key)) { throw "Key file not found: $Key" }
    # Windows OpenSSH refuses keys readable by other users
    icacls $Key /inheritance:r /grant:r "$($env:USERNAME):R" | Out-Null

    git fetch origin main
    $tar = Join-Path $env:TEMP "tank.tar.gz"
    git archive --format=tar.gz -o $tar $Ref
    if ($LASTEXITCODE -ne 0) { throw "git archive failed" }

    $sshOpts = @("-i", $Key, "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15")
    scp @sshOpts $tar "ubuntu@${Ip}:~/tank.tar.gz"
    if ($LASTEXITCODE -ne 0) { throw "scp failed" }

    # Wait for first-boot setup (user-data) to finish, then unpack over ~/tank (data/ is kept)
    $remote = "cloud-init status --wait >/dev/null 2>&1; " +
              "tar -xzf ~/tank.tar.gz -C ~/tank && " +
              "~/tank/.venv/bin/pip install -q -r ~/tank/requirements-host.txt && " +
              "sudo systemctl restart tank-host && sleep 2 && systemctl is-active tank-host"
    ssh @sshOpts "ubuntu@$Ip" $remote
    if ($LASTEXITCODE -ne 0) { throw "remote setup failed (check: ssh ... journalctl -u tank-host -n 50)" }
}

# Point the client at this host, unless server.json already holds a fixed name (DuckDNS, S-053)
$serverFile = Join-Path $repo "server.json"
$current = ""
try { $current = (Get-Content $serverFile -Raw | ConvertFrom-Json).ec2_host } catch { }
if ($current -and $current -notmatch '^\d+\.\d+\.\d+\.\d+$') {
    Write-Host "server.json keeps $current (fixed name; DuckDNS updates its IP)"
} else {
    $json = '{' + "`n" + '  "ec2_host": "' + $Ip + '",' + "`n" + '  "port": 7777' + "`n" + '}' + "`n"
    [System.IO.File]::WriteAllText($serverFile, $json)
    Write-Host "server.json -> $Ip"
}

python -X utf8 -I main.py ping $Ip --port 7777 --count 10
