"""개발용 자동 업데이트 테스트 (client/dev_update.py). 담당: 에이전트 D.

진짜 임시 git 저장소(원격 bare + 사용자 복제본 + 다른 개발자 복제본)를 만들어 확인한다.
pip 설치만 가짜로 바꿔 끼운다 (네트워크 없이 돌도록).
"""

import shutil
import subprocess
import sys

import pytest

from client import dev_update

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git이 없는 환경")


def git(cwd, *args):
    """테스트용 git 실행 (작성자 이름을 고정해 전역 설정 없이도 커밋되게)."""
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main",
                        *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def repos(tmp_path):
    """(원격, 사용자 복제본, 다른 개발자 복제본). 첫 커밋에 requirements.txt와 a.txt."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    dev = tmp_path / "dev"
    git(tmp_path, "clone", str(origin), str(dev))
    git(dev, "checkout", "-b", "main")
    (dev / "requirements.txt").write_text("ursina\n")
    (dev / "a.txt").write_text("1\n")
    git(dev, "add", ".")
    git(dev, "commit", "-m", "first")
    git(dev, "push", "origin", "main")
    user = tmp_path / "user"
    git(tmp_path, "clone", str(origin), str(user))
    return origin, user, dev


class PipSpy:
    """git은 진짜로 실행하고, pip 설치만 가짜로 성공시키며 기록한다."""

    def __init__(self, pip_rc=0):
        self.pip_calls = []
        self.pip_rc = pip_rc

    def __call__(self, cmd, **kw):
        if "pip" in cmd:
            self.pip_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, self.pip_rc, "", "설치 실패" if self.pip_rc else "")
        return subprocess.run(cmd, **kw)


def push_change(dev, name, text, msg="change"):
    """다른 개발자가 파일을 바꿔 main에 올린다."""
    (dev / name).write_text(text)
    git(dev, "add", name)
    git(dev, "commit", "-m", msg)
    git(dev, "push", "origin", "main")
    return git(dev, "rev-parse", "HEAD")


def test_dev_mode_flag():
    """TANK_DEV가 1/true/yes/on일 때만 개발 모드."""
    assert dev_update.is_dev_mode({"TANK_DEV": "1"})
    assert dev_update.is_dev_mode({"TANK_DEV": "On"})
    assert not dev_update.is_dev_mode({"TANK_DEV": "0"})
    assert not dev_update.is_dev_mode({})


def test_pulls_new_commit_and_asks_restart(repos):
    """원격에 새 커밋이 있으면 받아 적용하고 다시 켜라고 한다. requirements가 그대로면 pip은 안 부른다."""
    _, user, dev = repos
    new = push_change(dev, "a.txt", "2\n")
    spy = PipSpy()
    res = dev_update.run_update(user, runner=spy)
    assert res.ok and res.restart, res.message
    assert res.new_head == new == git(user, "rev-parse", "HEAD")
    assert (user / "a.txt").read_text() == "2\n"
    assert spy.pip_calls == []
    assert "업데이트 완료" in res.message


def test_reinstalls_when_requirements_change(repos):
    """requirements.txt가 바뀌면 pip install -r requirements.txt를 부른다."""
    _, user, dev = repos
    push_change(dev, "requirements.txt", "ursina\nsympy\n")
    spy = PipSpy()
    res = dev_update.run_update(user, runner=spy, python="py")
    assert res.ok and res.restart
    assert spy.pip_calls == [["py", "-m", "pip", "install", "-r", "requirements.txt"]]
    assert "패키지" in res.message


def test_pip_failure_reported(repos):
    """pip 설치가 실패하면 다시 켜지 않고 안내한다."""
    _, user, dev = repos
    push_change(dev, "requirements.txt", "ursina\nnumpy\n")
    res = dev_update.run_update(user, runner=PipSpy(pip_rc=1))
    assert not res.ok and not res.restart and "설치에 실패" in res.message


def test_already_latest(repos):
    """받을 것이 없으면 이미 최신."""
    _, user, _ = repos
    res = dev_update.run_update(user, runner=PipSpy())
    assert res.ok and not res.restart and res.message == "이미 최신입니다"


def test_local_changes_block_update(repos):
    """커밋 안 한 수정이 있으면 건드리지 않는다."""
    _, user, dev = repos
    push_change(dev, "a.txt", "2\n")
    (user / "a.txt").write_text("내 수정\n")
    before = git(user, "rev-parse", "HEAD")
    res = dev_update.run_update(user, runner=PipSpy())
    assert not res.ok and "커밋하지 않은 수정" in res.message
    assert git(user, "rev-parse", "HEAD") == before
    assert (user / "a.txt").read_text() == "내 수정\n"


def test_untracked_files_do_not_block(repos):
    """추적하지 않는 새 파일(예: 데이터)은 업데이트를 막지 않는다."""
    _, user, dev = repos
    push_change(dev, "a.txt", "3\n")
    (user / "note.tmp").write_text("x")
    assert dev_update.run_update(user, runner=PipSpy()).ok


def test_other_branch_refused(repos):
    """main이 아니면 업데이트하지 않는다."""
    _, user, _ = repos
    git(user, "checkout", "-b", "feature")
    res = dev_update.run_update(user, runner=PipSpy())
    assert not res.ok and "feature" in res.message


def test_fetch_failure_is_friendly(repos, tmp_path):
    """원격에 닿지 못하면 네트워크 안내."""
    _, user, _ = repos
    git(user, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    res = dev_update.run_update(user, runner=PipSpy())
    assert not res.ok and "네트워크" in res.message


def test_not_a_repo_and_no_git(tmp_path):
    """git 저장소가 아니거나 git이 없으면 안내만 한다."""
    res = dev_update.run_update(tmp_path, runner=PipSpy())
    assert not res.ok and "저장소가 아니" in res.message
    res = dev_update.run_update(tmp_path, git_exists=lambda: False)
    assert not res.ok and "git을 찾을 수 없어" in res.message


def test_restart_command_uses_current_python():
    """다시 켜는 명령은 지금 파이썬 실행 파일로 시작하고, relaunch는 그 명령을 그대로 띄운다."""
    cmd = dev_update.restart_command()
    assert cmd[0] == sys.executable
    seen = {}
    dev_update.relaunch(popen=lambda c, cwd: seen.update(cmd=c, cwd=cwd))
    assert seen["cmd"] == cmd and seen["cwd"] == str(dev_update.ROOT)
