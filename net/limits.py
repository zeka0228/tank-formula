"""호스트 과부하 방지 장치 (S-057). 담당: 에이전트 E.

악의적이거나 지나친 반복 요청이 작은 EC2의 CPU, 메모리, DB를 다 쓰지 못하게 하는 가벼운 상한이다.
보안용 로그인 잠금(비밀번호를 여러 번 틀리면 막기)은 아니다. 그건 '추후 고민할 점'으로 남겨 두었다.

- TokenBucket: 초당 rate개씩 채워지고 최대 burst개까지 모이는 토큰 통. 요청 하나에 토큰 하나.
  평소처럼 쓰면 걸리지 않고, 연타가 이어질 때만 막힌다.
- PeerLimits: 주소(IP)별 동시 연결 수와 무거운 요청(계정, 기록 조회)의 토큰 통을 관리한다.
  클라이언트는 계정, 기록 조회마다 새 연결을 열기 때문에, 연결 단위가 아니라 IP 단위로 세야 연타가 막힌다.

IP별 연결 수, 계정 요청, 기록 조회 상한은 2026-12-02 부하 테스트 뒤 올렸다. 정식 서비스 기준이 아니라
시연(학교 와이파이 공인 IP 하나 뒤 30명이 1시간)이라는 테스트 환경 때문에 푼 값이다. 각 줄에 [테스트 환경 때문에 푼 값]으로 표시.

같은 PC(루프백) 주소는 IP 제한에서 뺀다. 같은 PC 두 창 시험, 로컬 서버 전환(S-051), 테스트가 한 주소에서
여러 연결을 열기 때문이다. 전체 연결 수 상한과 연결당 메시지 속도 상한은 루프백에도 걸린다.
"""

from __future__ import annotations

import ipaddress
from typing import Callable

# 수치 (07 네트워크 · 과부하 방지). 정상 플레이에서 닿지 않는 값으로 잡았다 (추측, 테스트 매치 뒤 조정)
MAX_CONNECTIONS = 200          # 호스트 전체 동시 연결 수
MAX_CONNECTIONS_PER_IP = 48    # 한 IP의 동시 연결 수 (16 → 48). [테스트 환경 때문에 푼 값] 시연 때 학교 와이파이(공인 IP 하나) 뒤 30명 + 메뉴 조회 연결
MSG_RATE, MSG_BURST = 60.0, 120.0           # 연결당 메시지: 초당 60개, 한 번에 120개까지 (drive 30/s + ping 등)
MAX_RATE_DROPS = 300           # 속도 상한으로 버린 메시지가 이만큼 쌓이면 연결을 끊는다
RATE_ERROR_INTERVAL = 1.0      # rate 오류를 다시 보내기 전 최소 간격 (초). 오류로 답장 폭탄이 되지 않게
ACCOUNT_RATE, ACCOUNT_BURST = 1.0, 8.0      # IP당 계정 요청(scrypt): 초당 1개, 한 번에 8개까지 (0.5/6 → 1/8). [테스트 환경 때문에 푼 값] 같은 IP 30명이 함께 가입, 로그인
HISTORY_RATE, HISTORY_BURST = 4.0, 40.0     # IP당 기록 조회(DB 읽기): 초당 4개, 한 번에 40개까지 (2/20 → 4/40). [테스트 환경 때문에 푼 값] 같은 IP 30명
DEBUG_RATE, DEBUG_BURST = 4.0, 30.0         # IP당 디버깅 보기 요청 (S-062): 창이 1~3초마다 3종류를 묻는다
GLOBAL_ACCOUNT_RATE, GLOBAL_ACCOUNT_BURST = 8.0, 16.0   # 호스트 전체 계정 요청 (IP를 바꿔 가며 보내는 경우)
ACCOUNT_CONCURRENCY = 2        # 동시에 처리하는 계정 요청 수 (scrypt 한 번 16 MB, 수십 ms)
MAX_OUT_QUEUE = 2000           # 보내지 못하고 쌓인 메시지 수. 넘으면 받지 않는 연결로 보고 끊는다


class TokenBucket:
    """초당 rate개씩 채워지고 최대 burst개까지 쌓이는 토큰 통.

    take()가 True면 요청을 받고, False면 지금은 너무 많다는 뜻이다. 시각은 clock()으로 읽는다
    (테스트에서 가짜 시계를 넣을 수 있게).
    """

    def __init__(self, rate: float, burst: float, clock: Callable[[], float]):
        self.rate = rate
        self.burst = burst
        self.clock = clock
        self.tokens = burst              # 처음에는 가득 찬 상태로 시작한다
        self.updated = clock()

    def take(self, cost: float = 1.0) -> bool:
        """토큰 cost개를 꺼낸다. 모자라면 꺼내지 않고 False."""
        now = self.clock()
        # 지난 시간만큼 채우되 burst를 넘기지 않는다 (시계가 뒤로 가도 음수로 빼지 않는다)
        self.tokens = min(self.burst, self.tokens + max(0.0, now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < cost:
            return False
        self.tokens -= cost
        return True

    def full(self) -> bool:
        """지금 가득 찼는지 (오래 안 쓴 IP의 기록을 지울 때 쓴다)."""
        now = self.clock()
        return self.tokens + max(0.0, now - self.updated) * self.rate >= self.burst


def peer_ip(peername: object) -> str:
    """writer.get_extra_info('peername') 값에서 IP 문자열만 꺼낸다. 모르면 빈 문자열."""
    if isinstance(peername, tuple) and peername:
        return str(peername[0])
    return ""


def is_loopback(ip: str) -> bool:
    """같은 PC 주소(127.x, ::1)인지. 빈 문자열(소켓 정보 없음)도 같은 PC로 본다."""
    if not ip:
        return True
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_loopback
    except ValueError:
        return False


class PeerLimits:
    """IP별 연결 수와 무거운 요청 토큰 통. 게임 루프(asyncio) 한 스레드에서만 쓴다."""

    def __init__(self, clock: Callable[[], float], limit_loopback: bool = False):
        self.clock = clock
        self.limit_loopback = limit_loopback   # 테스트에서 루프백에도 IP 제한을 걸 때 True
        self.total = 0                          # 지금 열린 연결 수 (전체)
        self.per_ip: dict[str, int] = {}        # IP → 지금 열린 연결 수
        self.account: dict[str, TokenBucket] = {}
        self.history: dict[str, TokenBucket] = {}
        self.debug: dict[str, TokenBucket] = {}
        self.global_account = TokenBucket(GLOBAL_ACCOUNT_RATE, GLOBAL_ACCOUNT_BURST, clock)
        # 디버그 창용 합계
        self.refused_conns = 0
        self.refused_requests = 0
        self.rate_drops = 0

    def _exempt(self, ip: str) -> bool:
        return not self.limit_loopback and is_loopback(ip)

    def open(self, ip: str) -> str | None:
        """새 연결을 받을지. 받으면 None(세기 시작), 거절이면 이유 문자열."""
        if self.total >= MAX_CONNECTIONS:
            self.refused_conns += 1
            return "서버 연결 수가 가득 찼습니다"
        if not self._exempt(ip) and self.per_ip.get(ip, 0) >= MAX_CONNECTIONS_PER_IP:
            self.refused_conns += 1
            return "이 주소에서 연결을 너무 많이 열었습니다"
        self.total += 1
        self.per_ip[ip] = self.per_ip.get(ip, 0) + 1
        return None

    def close(self, ip: str) -> None:
        """open이 받아들인 연결이 닫혔다."""
        self.total = max(0, self.total - 1)
        n = self.per_ip.get(ip, 0) - 1
        if n > 0:
            self.per_ip[ip] = n
        else:
            self.per_ip.pop(ip, None)
            self._forget(ip)

    def _forget(self, ip: str) -> None:
        """연결이 하나도 없고 통이 다시 가득 찬 IP는 지운다 (기록이 끝없이 쌓이지 않게)."""
        for table in (self.account, self.history, self.debug):
            b = table.get(ip)
            if b is not None and b.full():
                del table[ip]

    def allow_account(self, ip: str) -> bool:
        """계정 요청(회원가입, 로그인, 프로필 편집, 개발자 경험치)을 받을지."""
        if not self._exempt(ip):
            b = self.account.get(ip)
            if b is None:
                b = self.account[ip] = TokenBucket(ACCOUNT_RATE, ACCOUNT_BURST, self.clock)
            if not b.take():
                self.refused_requests += 1
                return False
        # 전체 통은 루프백도 함께 센다 (IP를 바꿔 가며 보내도 scrypt 총량을 묶는다)
        if not self.global_account.take():
            self.refused_requests += 1
            return False
        return True

    def allow_history(self, ip: str) -> bool:
        """기록 조회(history_request)를 받을지."""
        if self._exempt(ip):
            return True
        b = self.history.get(ip)
        if b is None:
            b = self.history[ip] = TokenBucket(HISTORY_RATE, HISTORY_BURST, self.clock)
        if not b.take():
            self.refused_requests += 1
            return False
        return True

    def allow_debug(self, ip: str) -> bool:
        """디버깅 보기 요청(debug_request, S-062)을 받을지. 개발자 확인 전에 거른다."""
        if self._exempt(ip):
            return True
        b = self.debug.get(ip)
        if b is None:
            b = self.debug[ip] = TokenBucket(DEBUG_RATE, DEBUG_BURST, self.clock)
        if not b.take():
            self.refused_requests += 1
            return False
        return True
