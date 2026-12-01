"""EC2가 꺼져 있을 때 로컬 서버로 실행되는 흐름 (S-051). test_endpoint.py의 test_gui_local_fallback이 별도 프로세스로 실행한다.

과제 검증 상황을 그대로 따라 한다: server.json에 EC2 주소가 있지만 응답하지 않음 → 게임 안에서 로컬 서버를 띄움
→ 계정 화면에 안내 문구 → 회원가입 (로컬 DB) → 머리 줄에 "로컬 서버" → 매칭 화면 호스트 "이 PC (로컬)"
→ 홈 → 창을 닫으면 로컬 서버가 멈춤.

    python -X utf8 -I tests/gui_local_fallback.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, menu_model as mm
    from client.fonts import setup_korean_font
    from net import endpoint

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    orig_save = mm.ClientConfig.save
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)

    # EC2 주소는 있지만 꺼져 있다 (아무도 듣지 않는 포트)
    server_file = tmp / "server.json"
    server_file.write_text(json.dumps({"ec2_host": "127.0.0.2", "port": free_port()}), encoding="utf-8")
    local_port = free_port()
    cfg = mm.ClientConfig(nickname="", host="3.35.10.20")      # 예전에 EC2에 붙던 PC라고 치자
    t0 = time.monotonic()
    target = endpoint.choose_target(saved=cfg.saved_ec2(), server_file=server_file, timeout=1.0,
                                    local_port=local_port)
    assert target.kind == "local" and time.monotonic() - t0 < 3, target
    local = endpoint.LocalServer(port=local_port, db_path=tmp / "local.db")
    assert local.start() and local.owned, local.error

    app = Ursina(title="로컬 전환 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg, target=target, local_server=local)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    def wait_until(cond, limit: float = 10.0) -> None:
        end = time.monotonic() + limit
        while time.monotonic() < end and not cond():
            step(1)
            time.sleep(0.01)
        step(3)

    def shot(name: str) -> None:
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    step(10)
    m = shell.view
    assert m.page == "account", m.page
    assert "응답하지 않아" in m.edit_status.text, m.edit_status.text
    assert "로컬" in m.conn_label.text, m.conn_label.text
    assert m.host_field.text == f"127.0.0.1:{local_port}", m.host_field.text
    shot("01_account_local_notice")

    # 회원가입: 로컬 DB에 계정이 생긴다
    m._set_mode("signup")
    step(2)
    m.nick_field.text = "grader"
    m.pw_field.text = "pw1234"
    m.pw2_field.text = "pw1234"
    m.submit_account()
    wait_until(lambda: m.page == "profile")
    assert m.page == "profile", m.edit_status.text
    assert (cfg.target, cfg.host, cfg.port, cfg.nickname) == ("local", "127.0.0.1", local_port, "grader"), cfg
    assert cfg.saved_ec2() == ("3.35.10.20", 7777)             # EC2 쪽 주소는 그대로 기억
    wait_until(lambda: not shell._fetching and shell.history is not None)
    shot("02_profile_local")

    m.open("match")
    step(3)
    assert m.match_btn.enabled
    shot("03_match_local")
    m.open("home")
    step(3)
    shot("04_home_local")

    shell.stop_local_server()
    assert not endpoint.probe([("127.0.0.1", local_port)], timeout=0.5)[0], "로컬 서버가 멈추지 않았다"
    assert (tmp / "local.db").exists()
    print("OK", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
