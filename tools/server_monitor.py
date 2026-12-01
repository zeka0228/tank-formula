"""서버 자원 측정 (부하 테스트용, EC2 같은 리눅스에서). 표준 라이브러리만 쓴다.

    python3 tools/server_monitor.py --minutes 65 --out data/monitor.csv            # 5초마다 한 줄
    python3 tools/server_monitor.py --summary data/monitor.csv                     # 다 끝난 뒤 요약

/proc를 읽어 5초마다 다음을 CSV로 남긴다.
- 호스트 프로세스(main.py host)의 CPU 사용률(코어 하나 = 100%), 메모리(RSS), 스레드 수
- 머신 전체 CPU 사용률(모든 코어 평균), steal(가상 머신에서 CPU를 빼앗긴 비율, t3 크레딧이 바닥나면 커진다)
- 남은 메모리, load average, 7777 포트에 붙은 TCP 연결 수
- 부하 봇을 같은 서버에서 돌리면 그 프로세스(tools/load_test.py)의 CPU도 따로 적는다 (호스트 몫과 나누려고)

t3 인스턴스의 CPU 크레딧: t3.micro는 vCPU 2개, 기준 사용률 10%(머신 전체 평균). 그보다 오래 쓰면 크레딧이 줄고,
다 쓰면(standard 모드) 기준 사용률로 묶인다. 요약에서 기준을 넘은 만큼을 크레딧(vCPU-분)으로 어림한다.
"""

from __future__ import annotations

import argparse
import csv
import os
import time
from pathlib import Path

CLK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
NCPU = os.cpu_count() or 1
BASELINE = 0.10            # t3.micro 기준 사용률 (vCPU당 10%)


def find_pid(pattern: str) -> int | None:
    """명령줄에 pattern이 들어간 프로세스 (자기 자신 제외)."""
    me = os.getpid()
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == me:
            continue
        try:
            cmd = Path(f"/proc/{d}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        # timeout, nohup 같은 감싼 명령 말고 파이썬 프로세스 자체만
        if pattern in cmd and "server_monitor" not in cmd and "python" in cmd.split(" ", 1)[0]:
            return int(d)
    return None


def proc_times(pid: int | None) -> tuple[float, int, int] | None:
    """(CPU 초, RSS bytes, 스레드 수)."""
    if pid is None:
        return None
    try:
        parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError:
        return None
    utime, stime = int(parts[11]), int(parts[12])
    threads, rss = int(parts[17]), int(parts[21])
    return (utime + stime) / CLK, rss * PAGE, threads


def cpu_line() -> list[int]:
    return [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]


def mem_available() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    return 0


def tcp_conns(port: int) -> int:
    """port에 연결된(ESTABLISHED) TCP 수 (IPv4, IPv6)."""
    n = 0
    hexport = f":{port:04X}"
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            for line in Path(f).read_text().splitlines()[1:]:
                p = line.split()
                if p[1].endswith(hexport) and p[3] == "01":
                    n += 1
        except OSError:
            pass
    return n


def monitor(minutes: float, out: str, interval: float, port: int) -> None:
    fields = ["time", "host_cpu_pct", "host_rss_mb", "host_threads", "bot_cpu_pct", "sys_cpu_pct",
              "steal_pct", "mem_avail_mb", "load1", "conns"]
    end = time.time() + minutes * 60
    host_pid = bot_pid = None
    prev_cpu = cpu_line()
    prev_host = prev_bot = None
    prev_t = time.monotonic()
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(fields)
        while time.time() < end:
            time.sleep(interval)
            if host_pid is None or proc_times(host_pid) is None:
                host_pid, prev_host = find_pid("main.py host"), None
            if bot_pid is None or proc_times(bot_pid) is None:
                bot_pid, prev_bot = find_pid("load_test.py"), None
            now = time.monotonic()
            dt = now - prev_t
            cur = cpu_line()
            d = [c - p for c, p in zip(cur, prev_cpu)]
            total = sum(d) or 1
            idle = d[3] + d[4]
            steal = d[7] if len(d) > 7 else 0
            sys_pct = 100.0 * (total - idle - steal) / total
            h, b = proc_times(host_pid), proc_times(bot_pid)
            host_pct = 100.0 * (h[0] - prev_host[0]) / dt if h and prev_host else ""
            bot_pct = 100.0 * (b[0] - prev_bot[0]) / dt if b and prev_bot else ""
            w.writerow([time.strftime("%H:%M:%S"),
                        round(host_pct, 1) if host_pct != "" else "", round(h[1] / 2**20, 1) if h else "",
                        h[2] if h else "", round(bot_pct, 1) if bot_pct != "" else "",
                        round(sys_pct, 1), round(100.0 * steal / total, 2), round(mem_available() / 2**20),
                        os.getloadavg()[0], tcp_conns(port)])
            f.flush()
            prev_cpu, prev_host, prev_bot, prev_t = cur, h, b, now


def summarize(path: str) -> None:
    rows = list(csv.DictReader(open(path, encoding="utf-8")))

    def col(name: str) -> list[float]:
        return [float(r[name]) for r in rows if r.get(name) not in ("", None)]

    def stat(v: list[float]) -> str:
        if not v:
            return "-"
        s = sorted(v)
        return f"평균 {sum(v) / len(v):.1f} / p95 {s[int(0.95 * (len(s) - 1))]:.1f} / 최대 {s[-1]:.1f}"

    print(f"표본 {len(rows)}개 ({rows[0]['time']} ~ {rows[-1]['time']})" if rows else "표본 없음")
    print("호스트 CPU % (코어 하나 = 100):", stat(col("host_cpu_pct")))
    print("호스트 메모리 MB:", stat(col("host_rss_mb")))
    print("봇 CPU % (같은 서버에서 돌린 경우):", stat(col("bot_cpu_pct")))
    print("머신 전체 CPU %:", stat(col("sys_cpu_pct")))
    print("steal %:", stat(col("steal_pct")))
    print("남은 메모리 MB:", stat(col("mem_avail_mb")))
    print("TCP 연결 수:", stat(col("conns")))
    host = col("host_cpu_pct")
    if host:
        # 호스트 몫만 머신 전체 평균으로 바꿔 기준(10%)과 비교한다. 1크레딧 = vCPU 하나를 100%로 1분
        avg_machine = sum(host) / len(host) / NCPU / 100.0
        minutes = len(host) * 5 / 60.0
        over = max(0.0, avg_machine - BASELINE) * NCPU * minutes
        print(f"호스트 몫 머신 평균 {avg_machine * 100:.1f}% (기준 {BASELINE * 100:.0f}%), "
              f"기준 초과분 어림 {over:.1f} 크레딧 ({minutes:.0f}분)")


def main() -> int:
    ap = argparse.ArgumentParser(description="서버 자원 측정 (부하 테스트용)")
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--out", default="data/monitor.csv")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--port", type=int, default=7777)
    ap.add_argument("--summary", default=None, help="측정을 하지 않고 이 CSV를 요약한다")
    args = ap.parse_args()
    if args.summary:
        summarize(args.summary)
    else:
        monitor(args.minutes, args.out, args.interval, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
