#!/bin/bash
# DuckDNS에 이 서버의 지금 공인 IP를 등록한다 (S-053).
# EC2는 시작할 때마다 공인 IP가 바뀌므로, 부팅 직후와 5분마다 duckdns.timer가 이 스크립트를 부른다.
# ip= 를 비워 보내면 DuckDNS가 요청을 보낸 주소(= 이 서버의 공인 IP)를 그대로 쓴다.
# 도메인과 토큰은 /etc/duckdns.env (root만 읽기)에만 있다. 저장소에는 넣지 않는다.
set -u
. /etc/duckdns.env    # DUCKDNS_DOMAIN=이름(.duckdns.org 빼고), DUCKDNS_TOKEN=토큰

# 부팅 직후에는 이름 풀이(DNS)가 1~2분 늦게 살아나기도 한다 (B-028: 첫 시도 5번이 모두 "Resolving timed out").
# 그래서 실패해도 3분 동안 5초 간격으로 다시 시도한다. 그래도 안 되면 5분 뒤 타이머가 다시 부른다.
deadline=$(( $(date +%s) + 180 ))
i=0
while :; do
    i=$((i + 1))
    # 토큰이 프로세스 목록에 보이지 않도록 URL은 표준 입력(-K -)으로 넘긴다
    out=$(printf 'url = "https://www.duckdns.org/update?domains=%s&token=%s&ip="
'               "$DUCKDNS_DOMAIN" "$DUCKDNS_TOKEN" | curl -fsS --max-time 10 -K - 2>&1)
    if [ "$out" = "OK" ]; then
        echo "duckdns: ${DUCKDNS_DOMAIN}.duckdns.org 갱신 OK (시도 $i번)"
        exit 0
    fi
    echo "duckdns: 실패 ($i): $out"
    [ "$(date +%s)" -ge "$deadline" ] && exit 1
    sleep 5
done
