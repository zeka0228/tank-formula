"""모든 모듈이 import되는지와 의존 규칙을 확인한다 (계약 에이전트)."""

import ast
import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

MODULES = [
    "core.types", "core.protocol", "core.formula", "core.levels",
    "core.terrain", "core.trajectory", "core.rules",
    "session", "main",
    "net.framing", "net.host", "net.client", "net.db",
    "client.app", "client.scene", "client.camera", "client.hud",
    "client.minimap", "client.input_panel", "client.fonts",
    "client.effects", "client.audio",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    """모듈 하나가 오류 없이 import된다."""
    importlib.import_module(name)


def _imported_roots(path: Path) -> set[str]:
    """파일이 import하는 최상위 모듈 이름을 모은다."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("path", sorted((ROOT / "core").glob("*.py")), ids=lambda p: p.name)
def test_core_dependency_rule(path):
    """core/는 ursina, net, client, session을 import하지 않는다 (02 아키텍처 · 의존 규칙)."""
    forbidden = {"ursina", "net", "client", "session", "main"}
    assert not (_imported_roots(path) & forbidden)


@pytest.mark.parametrize("path", sorted((ROOT / "net").glob("*.py")), ids=lambda p: p.name)
def test_net_dependency_rule(path):
    """net/은 ursina와 client를 import하지 않는다 (호스트는 화면 없이 돈다)."""
    assert not (_imported_roots(path) & {"ursina", "client"})


def test_main_local_opens_client_with_local_session(monkeypatch, capsys):
    """python main.py local은 LocalSession을 만들어 client.app.run_app에 넘긴다 (통합, 에이전트 C).

    실제 창은 열지 않도록 run_app을 가짜로 바꾼다. (test_local_match.py에 화면 없는 실제 실행 테스트가 있다)
    """
    pytest.importorskip("ursina")
    import client.app
    import main
    from session import LocalSession

    opened = []
    monkeypatch.setattr(client.app, "run_app", lambda session, **kw: opened.append(session))
    assert main.main(["local", "--seed", "7", "--level", "2"]) == 0
    assert len(opened) == 1 and isinstance(opened[0], LocalSession)
    assert (opened[0].seed, opened[0].level_id) == (7, 2)
    assert "seed 7" in capsys.readouterr().out


def test_main_local_bad_level(capsys):
    """범위 밖 레벨이면 창을 열지 않고 종료 코드 2."""
    import main
    assert main.main(["local", "--level", "9"]) == 2
