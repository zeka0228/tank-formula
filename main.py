"""실행 진입점.

    python main.py                               # 메인 화면 (EC2가 꺼져 있으면 이 PC 안의 로컬 서버로)
    python main.py menu --offline                # EC2를 찾지 않고 바로 로컬 서버로
    python main.py local                         # 오프라인 대전 (같은 PC 2인 핫시트)
    python main.py ai --level 3 --difficulty hard  # AI 대전 (서버 없이, 개발·확인용. 메뉴는 잠긴 레벨을 막는다)
    python main.py host --port 7777 --db data/tank.db
    python main.py join <ip> --port 7777 --name A
    python main.py ping <ip> --port 7777            # 왕복 지연 측정
    python main.py xp <닉네임> 300 --db data/tank.db  # 관리용: 경험치 더하기 (시연 준비)

local은 에이전트 C(통합)와 D, host/join은 에이전트 E가 채운다.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# `python -X utf8 -I main.py`로 실행하면 -I 때문에 스크립트 폴더가 import 경로에 들어가지 않는다.
# core, net, client, session을 import할 수 있도록 저장소 루트를 직접 넣는다.
_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DEFAULT_PORT = 7777


def build_parser() -> argparse.ArgumentParser:
    """실행 인자 파서를 만든다. 테스트에서도 쓰도록 함수로 분리한다."""
    parser = argparse.ArgumentParser(prog="main.py", description="수식 탱크 대전")
    sub = parser.add_subparsers(dest="mode")   # 모드를 안 적으면 메인 화면

    menu = sub.add_parser("menu", help="메인 화면 (기본). EC2가 응답하지 않으면 이 PC 안의 로컬 서버로 실행")
    menu.add_argument("--server", default=None,
                      help="이번만 이 EC2 주소로 (예: 3.35.10.20 또는 3.35.10.20:7777). 없으면 server.json")
    menu.add_argument("--offline", action="store_true", default=None,
                      help="EC2를 찾지 않고 바로 로컬 서버로 실행")
    menu.add_argument("--multi", action="store_true", default=None,
                      help="게임 창을 여러 개 켤 수 있게 한다 (개발용: 한 PC에서 대전 시험). 환경 변수 TANK_MULTI=1과 같음")

    local = sub.add_parser("local", help="오프라인 대전: 같은 PC에서 2인 대전")
    local.add_argument("--seed", type=int, default=None, help="지형 시드 (없으면 무작위)")
    local.add_argument("--level", type=int, default=1, help="레벨 번호 (1~5)")

    ai = sub.add_parser("ai", help="AI 대전: 서버 없이 AI와 1대1 (18 AI 대전)")
    ai.add_argument("--seed", type=int, default=None, help="지형 시드 (없으면 무작위)")
    ai.add_argument("--level", type=int, default=1, help="레벨 번호 (1~5)")
    ai.add_argument("--difficulty", default="normal", choices=["easy", "normal", "hard"],
                    help="AI 난이도: easy(쉬움), normal(보통), hard(어려움)")

    host = sub.add_parser("host", help="화면 없는 호스트 서버")
    host.add_argument("--port", type=int, default=DEFAULT_PORT)
    host.add_argument("--db", default=None, help="SQLite 파일 경로 (예: data/tank.db)")
    host.add_argument("--level", type=int, default=None,
                      help="모든 판을 이 레벨로 고정 (없으면 참가자 레벨로 매칭, 판 레벨은 낮은 쪽)")
    host.add_argument("--seed", type=int, default=None)
    host.add_argument("--players", type=int, default=2,
                      help="모드를 고르지 않은 접속의 기본 인원: 2(1대1) 또는 4(4인 개인전)")
    host.add_argument("--bind", default="0.0.0.0", help="받을 주소 (기본 모든 주소)")
    host.add_argument("--keep", action="store_true",
                      help="판이 끝나도 끄지 않고 계속 매칭한다 (방 여러 개 동시 진행)")
    host.add_argument("--debug-key", default=None,
                      help="디버그 창 열쇠. --debug-bind가 루프백 밖일 때만 필요 (없으면 환경 변수 TANK_DEBUG_KEY). "
                           "개발자 모드와는 상관없다: 개발자 모드는 DB의 개발자 계정으로만 연다 (S-061)")
    host.add_argument("--debug-port", type=int, default=None,
                      help="디버그 창(로그, DB, 네트워크 현황)을 이 포트에 연다. 예: 7780 (없으면 열지 않음)")
    host.add_argument("--debug-bind", default="127.0.0.1",
                      help="디버그 창 주소 (기본 127.0.0.1, 같은 PC만). 다른 주소면 --debug-key가 필요")

    host.add_argument("--tls-cert", default=None,
                      help="TLS 인증서 파일. --tls-key와 함께 주면 게임 포트를 암호화한다 (EC2, S-056)")
    host.add_argument("--tls-key", default=None, help="TLS 개인 키 파일 (서버에만 둔다. 저장소에 올리지 않는다)")

    join = sub.add_parser("join", help="호스트에 접속")
    join.add_argument("ip", help="호스트 주소")
    join.add_argument("--port", type=int, default=DEFAULT_PORT)
    join.add_argument("--name", default="플레이어", help="닉네임 (2~16자)")
    join.add_argument("--token", default=None, help="재접속 토큰 (프로그램을 다시 켜서 같은 자리로 돌아갈 때)")
    join.add_argument("--mode", dest="match_mode", default="", choices=["", "duel", "ffa", "team"],
                      help="공개 매칭 모드: duel(1대1), ffa(4인 개인전), team(2대2). 없으면 호스트 기본")
    join.add_argument("--room", default="",
                      help="커스텀 방: new면 새 방을 만들고 코드를 받는다, 코드를 적으면 그 방에 들어간다")
    join.add_argument("--no-friendly-fire", action="store_true", help="새 커스텀 방에서 아군 피해를 끈다")
    join.add_argument("--same-level", action="store_true", help="공개 매칭에서 레벨이 같은 사람하고만 묶는다")

    ping = sub.add_parser("ping", help="호스트까지 왕복 지연 측정 (자리를 차지하지 않음)")
    ping.add_argument("ip", help="호스트 주소")
    ping.add_argument("--port", type=int, default=DEFAULT_PORT)
    ping.add_argument("--count", type=int, default=20, help="측정 횟수")

    debug = sub.add_parser("debug", help="디버그 창 열기 (로그, 네트워크 현황. DB 현황은 게임의 디버깅 보기에서만, S-062)")
    debug.add_argument("--url", default=None,
                       help="호스트 디버그 주소 (예: http://127.0.0.1:7780). 없으면 이 PC의 7780")
    debug.add_argument("--db", default=None, help="호스트 없이 DB 파일만 본다 (예: data/tank.db)")
    debug.add_argument("--port", type=int, default=7781, help="--db로 볼 때 이 PC에서 쓸 포트")
    debug.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않고 주소만 출력")

    xp = sub.add_parser("xp", help="관리용: 플레이어 경험치를 더하거나 뺀다 (호스트를 끈 상태에서)")
    xp.add_argument("nickname", help="닉네임")
    xp.add_argument("amount", type=int, help="더할 경험치 (음수면 뺌)")
    xp.add_argument("--db", default="data/tank.db", help="SQLite 파일 경로")

    # 개발자 계정 켜고 끄기 (S-061). 개발자 모드에 들어가는 길은 DB의 이 표시(players.role) 하나뿐이다
    dev = sub.add_parser("dev", help="관리용: 계정의 개발자 표시를 켜거나 끈다 (호스트를 끈 상태에서)")
    dev.add_argument("nickname", help="닉네임")
    dev.add_argument("switch", nargs="?", choices=("on", "off"), default=None, help="on 또는 off (없으면 지금 값만 출력)")
    dev.add_argument("--db", default="data/tank.db", help="SQLite 파일 경로 (로컬 서버는 data/local.db)")
    return parser


def make_local_session(seed: int | None, level_id: int, names: list[str] | None = None):
    """오프라인 대전(핫시트)용 LocalSession을 만든다. seed가 없으면 무작위로 정해 화면에 알려 준다.

    ursina 없이도 부를 수 있게 분리했다 (테스트에서 사용).
    """
    import random

    from core import levels
    from session import LocalSession

    if seed is None:
        seed = random.randrange(1_000_000)
    levels.get_level(level_id)   # 범위 밖 레벨이면 ValueError
    return LocalSession(seed=seed, level_id=level_id, names=names or ["A", "B"])


def run_local(args: argparse.Namespace) -> int:
    """같은 PC 2인 핫시트: LocalSession을 만들고 Ursina 창을 연다 (통합: 에이전트 C)."""
    try:
        session = make_local_session(args.seed, args.level)
    except ValueError as exc:
        print(f"시작할 수 없습니다: {exc}")
        return 2
    print(f"오프라인 대전 시작: seed {session.seed}, 레벨 {session.level_id}")
    from client.app import run_app   # ursina는 여기서만 불러온다 (host 모드는 ursina 없이 동작)

    run_app(session)
    return 0


def run_ai(args: argparse.Namespace) -> int:
    """AI 대전을 메뉴 없이 바로 연다 (개발·확인용). 나는 탱크 0, AI는 탱크 1."""
    import random

    from core import levels
    from session import AiSession

    try:
        levels.get_level(args.level)
    except ValueError as exc:
        print(f"시작할 수 없습니다: {exc}")
        return 2
    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    session = AiSession(seed=seed, level_id=args.level, difficulty=args.difficulty)
    print(f"AI 대전 시작: seed {seed}, 레벨 {args.level}, 난이도 {session.skill.name}")
    from client.app import run_app

    run_app(session, my_id=AiSession.HUMAN_ID)
    return 0


def run_host_mode(args: argparse.Namespace) -> int:
    """host: 화면 없는 호스트 서버를 띄운다. ursina 없이 돈다 (EC2용). 담당: 에이전트 E."""
    from net.host import run_host
    run_host(args.port, args.db, level_id=args.level, seed=args.seed, players=args.players,
             bind=args.bind, keep=args.keep, debug_key=args.debug_key or os.environ.get("TANK_DEBUG_KEY") or None,
             debug_port=args.debug_port, debug_bind=args.debug_bind,
             tls_cert=args.tls_cert, tls_key=args.tls_key)
    return 0


def run_debug_mode(args: argparse.Namespace) -> int:
    """debug: 디버그 창을 브라우저로 연다. --db면 호스트 없이 DB 파일만 읽기 전용으로 띄운다. 담당: 에이전트 F."""
    from net import debug
    if args.db:
        try:
            debug.serve_db(args.db, port=args.port, open_browser=not args.no_browser)
        except FileNotFoundError as exc:
            print(exc)
            return 2
        return 0
    url = args.url or f"http://127.0.0.1:{debug.DEFAULT_DEBUG_PORT}/"
    print(f"디버그 창: {url}")
    if not args.no_browser:
        debug.open_window(url)
    return 0


def run_join_mode(args: argparse.Namespace) -> int:
    """join: 호스트에 접속해 게임 화면을 연다. 담당: 에이전트 E."""
    from net.host import code_version
    from session import RemoteSession

    session = RemoteSession(args.ip, args.port, args.name, token=args.token, version=code_version(),
                            mode=args.match_mode, room=args.room, friendly_fire=not args.no_friendly_fire,
                            same_level=args.same_level)
    print(f"{args.ip}:{args.port}에 접속하는 중…")
    if not session.connect():
        print(f"접속 실패: {session.last_error or '응답이 없습니다'}")
        session.close()
        return 1
    print(f"접속됨: {session.my_id}번 자리. 재접속 토큰 {session.token}")
    try:
        from client.app import run_app
        run_app(session, my_id=session.my_id)
    finally:
        session.close()
    return 0


def run_ping_mode(args: argparse.Namespace) -> int:
    """ping: 호스트에 ping만 보내 왕복 지연을 잰다 (07 · 지연 예산 실측용). 담당: 에이전트 E."""
    import asyncio

    from net.client import measure_rtt

    try:
        rtts = asyncio.run(measure_rtt(args.ip, args.port, args.count))
    except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
        print(f"측정 실패: {exc}")
        return 1
    ms = sorted(r * 1000 for r in rtts)
    if not ms:
        print("측정 실패: 응답이 없습니다")
        return 1
    print(f"{args.ip}:{args.port} 왕복 지연 {len(ms)}회: "
          f"최소 {ms[0]:.1f} ms, 중앙값 {ms[len(ms) // 2]:.1f} ms, 최대 {ms[-1]:.1f} ms")
    return 0


def run_xp_mode(args: argparse.Namespace) -> int:
    """xp: DB의 경험치를 바꾼다. 시연 전에 레벨을 맞춰 둘 때 쓴다 (호스트가 꺼져 있을 때)."""
    from core import progression
    from net.db import Store

    if not Path(args.db).exists():
        print(f"DB 파일이 없습니다: {args.db}")
        return 1
    with Store(args.db) as store:
        try:
            xp = store.grant_xp(args.nickname, args.amount)
        except ValueError as exc:
            print(f"바꿀 수 없습니다: {exc}")
            return 1
    print(f"{args.nickname}: 경험치 {xp}, 레벨 {progression.level_for_xp(xp)}")
    return 0


def run_dev_mode(args: argparse.Namespace) -> int:
    """dev: 계정의 개발자 표시를 보거나 켜고 끈다 (S-061)."""
    from net.db import ROLE_DEV, Store

    if not Path(args.db).exists():
        print(f"DB 파일이 없습니다: {args.db}")
        return 1
    with Store(args.db) as store:
        if args.switch is not None:
            try:
                store.set_dev(args.nickname, args.switch == "on")
            except ValueError as exc:
                print(f"바꿀 수 없습니다: {exc}")
                return 1
        role = store.role(args.nickname)
    if not role:
        print(f"없는 닉네임입니다: {args.nickname}")
        return 1
    print(f"{args.nickname}: 개발자 {'켜짐' if role == ROLE_DEV else '꺼짐'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """인자를 읽어 모드별로 실행한다. 종료 코드를 돌려준다."""
    args = build_parser().parse_args(argv)
    if args.mode in (None, "menu"):
        import singleton
        # 게임 아이콘을 여러 번 눌러도 창은 하나만 (B-025). 이미 켜져 있으면 그 창을 앞으로 꺼내고 끝낸다
        if not singleton.multi_allowed(getattr(args, "multi", None)) and not singleton.acquire():
            singleton.focus_existing()
            print("게임이 이미 켜져 있습니다. 켜져 있는 창을 앞으로 가져옵니다.")
            return 0
        from client.menu import run_menu   # ursina는 여기서만 불러온다
        run_menu(server=getattr(args, "server", None), offline=getattr(args, "offline", None))
        return 0
    if args.mode == "local":
        return run_local(args)
    if args.mode == "ai":
        return run_ai(args)
    if args.mode == "host":
        return run_host_mode(args)
    if args.mode == "join":
        return run_join_mode(args)
    if args.mode == "ping":
        return run_ping_mode(args)
    if args.mode == "xp":
        return run_xp_mode(args)
    if args.mode == "dev":
        return run_dev_mode(args)
    if args.mode == "debug":
        return run_debug_mode(args)
    print(f"'{args.mode}' 모드는 아직 구현 안 됨")
    return 0


# 모드별 로그 파일 이름 (applog.py, logs/<이름>.txt). ping, xp 같은 짧은 관리 명령은 화면 출력만
LOG_PROCESS = {None: "client", "menu": "client", "local": "client", "ai": "client", "join": "client",
               "host": "host", "debug": "debug"}


def cli(argv: list[str] | None = None) -> int:
    """명령줄 진입점: 로그 파일과 예외 훅을 건 뒤 main을 실행한다 (S-038).

    테스트는 main()을 바로 불러 로그 파일을 만들지 않는다.
    """
    import applog
    args = build_parser().parse_args(argv)
    process = LOG_PROCESS.get(args.mode)
    if process is None:
        return main(argv)
    applog.setup_logging(process, panda=(process == "client"))
    return applog.run_guarded(process, lambda: main(argv))


if __name__ == "__main__":
    sys.exit(cli())
