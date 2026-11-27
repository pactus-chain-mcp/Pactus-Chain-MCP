"""Injection abuse case: the grep-level review, automated.
Chain data (memo, moniker, raw hex, node errors) must stay opaque: the
production code and our dev tooling have no path to evaluate, exec, shell
out, or template-render anything. The scan is AST-based — real call sites
only — so prose that merely names a token cannot trip it. What it catches:
bare or imported calls to the banned names (incl. getattr/__import__, the
usual static-scan evasions), any .render() or banned method on ANY receiver
(builtins.exec(), o.system(), string.Template()), and shell=True. What it
does not catch: string-built names (getattr(os, "sys" + "tem")), and the
test harness's sh -c strings (documented exclusion: every dynamic part is
shlex.quote'd). It is a drift backstop; the boundary is that src/ has no
subprocess at all. Runs Docker-free in the pre-commit layer.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent.parent
# Production + our dev tooling. tests/ is the harness: it spawns the server
# with the accepted list-arg pattern (see the docstring exclusion above).
SCAN_ROOTS = [REPO / "src" / "pactus_chain_mcp", REPO / "dev"]

# Call targets, whatever the binding is called: o.system, builtins.exec...
_BANNED_ATTRS = {"eval", "exec", "system", "popen", "render", "Template"}
# Bare-name calls. getattr/__import__ are banned too: they hide names from
# a static scan (unused in src/ and dev/ today).
_BANNED_NAMES = _BANNED_ATTRS | {"__import__", "getattr"}


def _violation(node: ast.AST) -> tuple[str, int] | None:
    if (
        isinstance(node, ast.keyword)
        and node.arg == "shell"
        and isinstance(node.value, ast.Constant)
        and node.value.value is True
    ):
        return "subprocess with shell=True", node.lineno
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name) and func.id in _BANNED_NAMES:
        return f"{func.id}() call", node.lineno
    if isinstance(func, ast.Attribute) and func.attr in _BANNED_ATTRS:
        base = func.value.id if isinstance(func.value, ast.Name) else "?"
        return f"{base}.{func.attr}() call", node.lineno
    return None


def scan_for_code_execution(root: Path) -> list[str]:
    hits: list[str] = []
    for py in sorted(root.rglob("*.py")):
        tree = ast.parse(py.read_text(), filename=str(py))
        for node in ast.walk(tree):
            hit = _violation(node)
            if hit:
                kind, lineno = hit
                hits.append(f"{kind}: {root / py.relative_to(root)}:{lineno}")
    return hits


@pytest.mark.parametrize("root", SCAN_ROOTS, ids=lambda p: str(p.relative_to(REPO)))
def test_no_code_execution_paths(root: Path) -> None:
    assert scan_for_code_execution(root) == []


def test_scanner_detects_planted_violation(tmp_path: Path) -> None:
    # Gate proof the check can fail: planted call sites are caught — incl.
    # the renamed-binding bypasses (builtins.exec, os.system, any .render) —
    # while a docstring that merely names a token is not.
    (tmp_path / "bad.py").write_text(
        "import os\n"
        "import builtins\n"
        "\n"
        "\n"
        "def f():\n"
        '    return eval("1") or builtins.exec("1") or os.system("ls")\n'
        "\n"
        "\n"
        "def g(t):\n"
        "    return t.render()\n"
    )
    (tmp_path / "doc.py").write_text('"""Never use eval( here."""\n')
    hits = scan_for_code_execution(tmp_path)
    kinds = sorted(h.split(":")[0] for h in hits)
    assert kinds == [
        "builtins.exec() call",
        "eval() call",
        "os.system() call",
        "t.render() call",
    ], hits
    assert not any(h.endswith("doc.py:1") for h in hits), hits


def test_scan_roots_exist() -> None:
    # A silent layout change must not make the review scan nothing.
    for root in SCAN_ROOTS:
        assert root.is_dir(), root
        assert any(root.rglob("*.py")), f"no .py files under {root} — path drifted"
