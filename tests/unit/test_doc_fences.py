"""Every code fence in the published docs is closed: an unclosed fence
makes a markdown renderer swallow the rest of the page (and a chat that
displays the README would show broken markup). Scope: README.md and docs/
(the published surface). A line whose stripped form starts with three
backticks and carries an info string (sh, json, powershell) opens a fence;
a bare three-backtick line closes it. Depth must never go negative and must
end at zero in every file.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).parent.parent.parent
BACKTICKS = "`" * 3


def _doc_files() -> list[Path]:
    return [REPO / "README.md"] + sorted((REPO / "docs").glob("*.md"))


def _check_file(path: Path) -> str:
    depth = 0
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith(BACKTICKS):
            continue
        if stripped == BACKTICKS:
            depth -= 1
            if depth < 0:
                return f"{path.name}:{lineno}: a closing fence with no open block"
        else:
            depth += 1
    if depth != 0:
        return f"{path.name}: {depth} unclosed fence block(s) at end of file"
    return ""


def test_every_doc_fence_is_closed() -> None:
    problems = [problem for problem in map(_check_file, _doc_files()) if problem]
    assert problems == [], "unclosed code fences:\n" + "\n".join(problems)


def test_fence_scanner_sees_the_real_files() -> None:
    # Drift guard: the scope must not silently shrink to nothing.
    files = _doc_files()
    assert len(files) >= 8, files
    assert any(f.name == "README.md" for f in files)
    assert any(f.name == "windows.md" for f in files)
