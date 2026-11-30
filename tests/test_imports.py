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


def test_main_local_prints_not_implemented(capsys):
    """python main.py local은 아직 구현 안 됨을 출력하고 0으로 끝난다."""
    import main
    assert main.main(["local"]) == 0
    assert "아직 구현 안 됨" in capsys.readouterr().out
