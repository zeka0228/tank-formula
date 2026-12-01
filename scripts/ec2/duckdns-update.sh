#!/bin/bash
# DuckDNS에 이 서버의 지금 공인 IP를 등록한다 (S-053).
# EC2는 시작할 때마다 공인 IP가 바뀌므로, 부팅 직후와 5분마다 duckdns.timer가 이 스크립트를 부른다.
# ip= 를 비워 보내면 DuckDNS가 요청을 보낸 주소(= 이 서버의 공인 IP)를 그대로 쓴다.
# 도메인과 토큰은 /etc/duckdns.env (root만 읽기)에만 있다. 저장소에는 넣지 않는다.
set -u
. /etc/duckdns.env    # DUCKDNS_DOMAIN=이름(.duckdns.org 빼고), DUCKDNS_TOKEN=토큰

for i in 1 2 3 4 5; do
    # 토큰이 프로세스 목록에 보이지 않도록 URL은 표준 입력(-K -)으로 넘긴다
    out=$(printf 'url = "https://www.duckdns.org/update?domains=%s&token=%s&ip="\n' \
              "$DUCKDNS_DOMAIN" "$DUCKDNS_TOKEN" | curl -fsS --max-time 10 -K - 2>&1)
    if [ "$out" = "OK" ]; then
        echo "duckdns: ${DUCKDNS_DOMAIN}.duckdns.org 갱신 OK"
        exit 0
    fi
    echo "duckdns: 실패 ($i/5): $out"
    sleep 5
done
exit 1
