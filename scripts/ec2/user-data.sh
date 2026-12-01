#!/bin/bash
# EC2를 처음 만들 때 "사용자 데이터"에 붙여 넣는 스크립트 (Ubuntu 24.04).
# 한 번만 돈다: 파이썬 가상환경과 sympy를 깔고, 부팅하면 호스트가 저절로 켜지게 systemd 서비스를 등록한다.
# 코드는 아직 없으므로 deploy.ps1이 ~/tank/main.py를 올린 뒤부터 서비스가 실제로 뜬다.
# 그다음 setup-tls.ps1을 한 번 돌려 게임 포트를 TLS로 바꾼다 (인증서와 개인 키는 서버에서 만든다, S-056).
set -euo pipefail

apt-get update
apt-get install -y python3-venv sqlite3 tmux

# 코드와 DB가 들어갈 자리. data/는 코드를 덮어써도 그대로 남는다
install -d -o ubuntu -g ubuntu /home/ubuntu/tank /home/ubuntu/tank/data
sudo -u ubuntu python3 -m venv /home/ubuntu/tank/.venv
sudo -u ubuntu /home/ubuntu/tank/.venv/bin/pip install -q sympy

# 인스턴스를 "시작"만 하면 호스트가 뜨도록 서비스로 등록한다 (판이 끝나도 새 로비를 여는 --keep)
cat > /etc/systemd/system/tank-host.service <<'UNIT'
[Unit]
Description=tank-formula game host
After=network-online.target
Wants=network-online.target
ConditionPathExists=/home/ubuntu/tank/main.py

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/tank
ExecStart=/home/ubuntu/tank/.venv/bin/python -X utf8 -I main.py host --port 7777 --db data/tank.db --keep
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable tank-host.service
