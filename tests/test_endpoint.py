"""EC2가 응답하지 않으면 로컬 서버로 가는 접속 대상 고르기 (S-051, net/endpoint.py, ClientConfig.use_target)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading

import pytest

from client import menu_model as mm
from net import endpoint
from net.client import account_request


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_server(tmp_path, host, port=7777):
    path = tmp_path / "server.json"
    path.write_text(json.dumps({"ec2_host": host, "port": port}), encoding="utf-8")
    return path


# server.json과 주소 ---------------------------------------------------------------
def test_server_file_reading(tmp_path):
    assert endpoint.load_server_file(write_server(tmp_path, "3.35.10.20", 7000)) == ("3.35.10.20", 7000)
    assert endpoint.load_server_file(write_server(tmp_path, "tank.duckdns.org")) == ("tank.duckdns.org", 7777)  # S-053 고정 이름
    assert endpoint.load_server_file(write_server(tmp_path, "")) is None          # 비어 있으면 EC2 없음
    assert endpoint.load_server_file(tmp_path / "none.json") is None              # 파일 없음
    (tmp_path / "bad.json").write_text("{broken", encoding="utf-8")
    assert endpoint.load_server_file(tmp_path / "bad.json") is None               # 깨진 파일


def test_repo_server_file_is_valid_json():
    """저장소에 커밋된 server.json은 읽을 수 있어야 한다 (비어 있으면 로컬로 간다)."""
    raw = json.loads(endpoint.SERVER_FILE.read_text(encoding="utf-8"))
    assert set(raw) == {"ec2_host", "port"}


def test_parse_address():
    assert endpoint.parse_address("3.35.10.20") == ("3.35.10.20", 7777)
    assert endpoint.parse_address("ec2.example.com:8000") == ("ec2.example.com", 8000)
    assert endpoint.parse_address("1.2.3.4:99999") is None
    assert endpoint.parse_address("a b") is None
    assert endpoint.parse_address("") is None


def test_candidates_order_and_dedupe(tmp_path):
    f = write_server(tmp_path, "3.3.3.3")
    got = endpoint.ec2_candidates("1.1.1.1:7000", ("3.3.3.3", 7777), server_file=f)
    assert got == [("1.1.1.1", 7000), ("3.3.3.3", 7777)]
    # 같은 PC 주소는 EC2 후보가 아니다
    assert endpoint.ec2_candidates(None, ("127.0.0.1", 7777), server_file=tmp_path / "x") == []


# 고르기 ---------------------------------------------------------------------------
def test_no_ec2_address_goes_local(tmp_path):
    t = endpoint.choose_target(server_file=tmp_path / "none.json")
    assert (t.kind, t.host, t.port) == ("local", "127.0.0.1", 7777)


def test_offline_flag_and_env(tmp_path):
    f = write_server(tmp_path, "3.3.3.3")
    assert endpoint.choose_target(offline=True, server_file=f).kind == "local"
    t = endpoint.target_from_env(environ={"TANK_OFFLINE": "1"}, server_file=f)
    assert t.kind == "local"


def test_dead_ec2_falls_back_to_local(tmp_path):
    """EC2가 꺼져 있으면 (접속 거부) 로컬로 간다. 과제 검증 상황."""
    port = free_port()                   # 아무도 듣지 않는 포트
    f = write_server(tmp_path, "127.0.0.3", port)
    t = endpoint.choose_target(override=f"127.0.0.2:{port}", server_file=f, timeout=0.5)
    assert t.kind == "local"
    assert "응답하지 않아" in t.reason


def test_silent_ec2_times_out(tmp_path):
    """포트는 열려 있지만 답이 없는 서버도 '응답 없음'으로 본다 (시간 안에 끝난다)."""
    srv = socket.socket()
    srv.bind(("127.0.0.2", 0))
    srv.listen()
    port = srv.getsockname()[1]
    try:
        t = endpoint.choose_target(override=f"127.0.0.2:{port}", server_file=tmp_path / "x", timeout=0.4)
    finally:
        srv.close()
    assert t.kind == "local"


def test_live_ec2_is_chosen(tmp_path):
    """우리 호스트가 응답하면 그 주소를 EC2로 고른다 (127.0.0.2를 EC2 대신 씀)."""
    port = free_port()
    # 127.0.0.2에서 듣는 호스트를 따로 띄운다
    from net.host import Host
    loop = asyncio.new_event_loop()
    holder, ready = {}, threading.Event()

    def run():
        asyncio.set_event_loop(loop)

        async def go():
            h = Host(port=port, bind="127.0.0.2", keep=True)
            await h.start()
            holder["h"] = h
            ready.set()
            await h.done.wait()
            await h.stop()
        loop.run_until_complete(go())

    th = threading.Thread(target=run, daemon=True)
    th.start()
    assert ready.wait(5)
    try:
        t = endpoint.choose_target(override=f"127.0.0.2:{port}", server_file=tmp_path / "x", timeout=2)
        assert (t.kind, t.host, t.port) == ("ec2", "127.0.0.2", port)
    finally:
        loop.call_soon_threadsafe(holder["h"].done.set)
        th.join(3)


# 로컬 서버 -------------------------------------------------------------------------
def test_local_server_signup_and_reuse(tmp_path):
    """로컬 서버를 띄우면 회원가입이 되고 DB 파일이 생긴다. 두 번째 창은 떠 있는 서버를 빌려 쓴다."""
    from core.protocol import Signup
    port = free_port()
    first = endpoint.LocalServer(port=port, db_path=tmp_path / "local.db")
    assert first.start() and first.owned
    try:
        res = asyncio.run(account_request("127.0.0.1", port, Signup("grader", "pass1234"), timeout=5))
        assert res.ok, res
        second = endpoint.LocalServer(port=port, db_path=tmp_path / "other.db")
        assert second.start() and not second.owned          # 같은 PC의 두 번째 게임 창
        second.stop()                                        # 빌려 쓴 서버는 멈추지 않는다
        res = asyncio.run(account_request("127.0.0.1", port, Signup("grader2", "pass1234"), timeout=5))
        assert res.ok
    finally:
        first.stop()
    assert (tmp_path / "local.db").exists()
    assert not (tmp_path / "other.db").exists()
    assert not endpoint.probe([("127.0.0.1", port)], timeout=0.5)[0]   # 멈춘 뒤에는 응답 없음


def test_local_server_port_taken_reports_error(tmp_path):
    """다른 프로그램이 포트를 쓰면 실패를 알리고 (게임은 로컬 대전만), 예외로 멈추지 않는다."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    port = srv.getsockname()[1]
    try:
        s = endpoint.LocalServer(port=port, db_path=tmp_path / "l.db")
        assert not s.start(timeout=3)
        assert s.error
        s.stop()
    finally:
        srv.close()


# 접속 대상마다 계정 따로 (ClientConfig) -------------------------------------------------
def test_profiles_keep_accounts_apart(tmp_path):
    cfg = mm.ClientConfig(nickname="alice", host="3.3.3.3", session="ec2-sess", xp=500, mmr=1600)
    cfg.use_target("local", "127.0.0.1", 7777)             # 예전 설정: 주소로 EC2라고 짐작
    assert cfg.target == "local"
    assert (cfg.session, cfg.xp, cfg.mmr) == ("", 0, 1500)   # 로컬 DB에는 아직 로그인 안 함
    assert cfg.nickname == "alice"                         # 입력칸에 미리 채울 닉네임
    cfg.session, cfg.xp = "local-sess", 150
    cfg.save(tmp_path / "c.json")

    cfg = mm.ClientConfig.load(tmp_path / "c.json")
    assert cfg.saved_ec2() == ("3.3.3.3", 7777)
    cfg.use_target("ec2", "3.3.3.3", 7777)
    assert (cfg.session, cfg.xp, cfg.mmr) == ("ec2-sess", 500, 1600)
    cfg.use_target("ec2", "4.4.4.4", 7777)                 # EC2를 다시 켜 IP가 바뀜: 계정은 그대로
    assert (cfg.host, cfg.session) == ("4.4.4.4", "ec2-sess")
    cfg.use_target("local", "127.0.0.1", 7777)
    assert (cfg.session, cfg.xp) == ("local-sess", 150)
    with pytest.raises(ValueError):
        cfg.use_target("moon", "x", 1)


def test_broken_profiles_in_file_are_ignored(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"target": "mars", "profiles": {"ec2": 3, "local": {"xp": "many"}}}), encoding="utf-8")
    cfg = mm.ClientConfig.load(p)
    assert cfg.target == "" and "ec2" not in cfg.profiles
    cfg.use_target("ec2", "3.3.3.3", 7777)
    cfg.use_target("local", "127.0.0.1", 7777)
    assert cfg.xp == 0                                     # 틀린 값은 기본값


def test_gui_local_fallback():
    """실제 Ursina 창에서 EC2가 꺼져 있을 때 로컬 서버로 가입까지 (tests/gui_local_fallback.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_local_fallback.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
