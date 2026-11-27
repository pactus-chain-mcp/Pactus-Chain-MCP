"""No internal references in shipped text: the standing rule, automated.

Code (src/, tests/, dev/), the docs and the package manifest never carry
this project's internal working records: numbered plans, subgoal or section
IDs, assumption or audit IDs, session dates, commit-hash evidence, or the
project's process vocabulary. Comments are self-contained — they explain
the code, not the session.

Two pattern layers:
- generic, in this file: the ID and date shapes, "milestone" and
  commit-hash evidence. Ships with the repo; it names no process
  vocabulary.
- internal, in local/local-work-patterns.json (git-excluded, never
  shipped): the process vocabulary. Applied when the file is present; on a
  fresh clone the generic layer alone still guards the shipped surfaces.

Scope: src/, tests/, dev/ (the recorded fixture data is data, not code),
docs/ and the shipped files README.md, LICENSE, .env.example,
pyproject.toml, .gitignore. The artifact-content scan in
test_artifact_gate applies every layer to the built wheel metadata, sdist
and .mcpb (uv.lock members are exempt: third-party index data).

Deliberate non-flags:
- "Fixture NN" names the tracked pinned files in dev/fixtures/ (e.g.
  26-get_account-absent.json): a stable project reference.
- ISO dates that are data or spec values (_ALLOWED_DATES): the MCP
  protocol versions, a synthetic test date, the recorded-fixture timestamp.
  Any other ISO date in a scanned file fails the gate.
- A quoted path-like constant alone on a line (the artifact gate names the
  folders and simulated leak paths it must catch): the same legitimate
  reference the manifest's sdist exclusion gets in .toml. A narrative line
  carries words and spaces; this shape never does.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).parent.parent.parent
SCAN_ROOTS = [REPO / "src", REPO / "tests", REPO / "dev", REPO / "docs"]
SCAN_FILES = [
    REPO / "README.md",
    REPO / "LICENSE",
    REPO / ".env.example",
    REPO / "pyproject.toml",
    REPO / ".gitignore",
]
SCAN_SUFFIXES = {".py", ".md", ".toml", ".sh"}
# Shipped surfaces: what a consumer can read (wheel src, sdist, .mcpb, repo).
SHIPPED_FILES = {
    REPO / "README.md",
    REPO / "LICENSE",
    REPO / ".env.example",
    REPO / "pyproject.toml",
    REPO / ".gitignore",
}
LOCAL_LAYER_FILE = REPO / "local" / "local-work-patterns.json"

# (name, scope, pattern); scope: "all" every scanned file, "code" non-.toml
# files, "shipped" shipped surfaces and artifact members only.
_GENERIC_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("plan reference", "all", re.compile(r"plans?[\s\-]?[0-9]", re.IGNORECASE)),
    ("subgoal ID", "all", re.compile(r"\bSG")),
    ("subgoal word", "all", re.compile(r"sub[\-]?goal", re.IGNORECASE)),
    ("section ID", "all", re.compile(r"\bS[0-9]")),
    ("milestone ID", "all", re.compile(r"\bM[0-9]")),
    ("assumption ID", "all", re.compile(r"\bA[0-9]")),
    ("decision ID", "all", re.compile(r"\bD[0-9]")),
    ("phase reference", "all", re.compile(r"phase\s?[0-9]", re.IGNORECASE)),
    ("session date", "all", re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")),
    ("milestone word", "all", re.compile(r"\bmilestone", re.IGNORECASE)),
    # A hash only counts as evidence next to the words that would cite it;
    # hex strings alone (tx ids, digests, nanopac numbers) are legitimate.
    ("commit evidence", "shipped", re.compile(r"\b(?:commit|HEAD)[\s:=]*[0-9a-f]{7,40}")),
)

# The deliberate non-flag for the internal tooling pattern: a quoted
# path-like constant alone on a line, not a narrative.
_PATH_CONSTANT = re.compile(r'^\s*"[A-Za-z0-9._/-]*",?\s*$')
_PATH_EXEMPT = {"tooling words"}

# ISO dates that are data or spec values, not session dates.
_ALLOWED_DATES = {
    "2025-06-18": "MCP protocol version (initialize handshake)",
    "2026-07-28": "MCP protocol version (per-request envelope)",
    "2000-01-01": "synthetic date in the daily-cap unit test",
    "2026-11-09": "recorded localnet fixture timestamp (fixed epoch)",
}


def load_local_layer() -> dict[str, Any] | None:
    """The internal pattern layer from the git-excluded file, or None on a
    fresh clone (where only the generic layer guards the tree)."""
    if not LOCAL_LAYER_FILE.is_file():
        return None
    data = json.loads(LOCAL_LAYER_FILE.read_text())
    patterns = [
        (
            p["name"],
            p.get("scope", "all"),
            re.compile(p["regex"], re.IGNORECASE if p.get("ignore_case") else 0),
        )
        for p in data.get("patterns", [])
    ]
    return {
        "patterns": patterns,
        "samples": data.get("samples", {}),
        "forbidden_components": data.get("forbidden_components", []),
    }


def _applies(scope: str, code: bool, shipped: bool) -> bool:
    if scope == "all":
        return True
    if scope == "code":
        return code
    return shipped


def _is_shipped(path: Path) -> bool:
    if path in SHIPPED_FILES:
        return True
    try:
        rel = path.resolve().relative_to(REPO)
    except ValueError:
        return False
    return len(rel.parts) > 0 and rel.parts[0] in ("src", "docs")


def _scan_lines(lines: list[str], *, code: bool, shipped: bool, display: str) -> list[str]:
    patterns = [p for p in _GENERIC_PATTERNS if _applies(p[1], code, shipped)]
    local = load_local_layer()
    if local is not None:
        patterns += [p for p in local["patterns"] if _applies(p[1], code, shipped)]
    hits: list[str] = []
    for lineno, line in enumerate(lines, 1):
        for name, _scope, pattern in patterns:
            if name in _PATH_EXEMPT and _PATH_CONSTANT.match(line):
                continue
            if pattern.search(line):
                hits.append(f"{name}: {display}:{lineno}: {line.strip()[:120]}")
    return hits


def _prepare(text: str) -> list[str]:
    for allowed in _ALLOWED_DATES:
        text = text.replace(allowed, "")
    return text.splitlines()


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(REPO))
    except ValueError:  # planted files live in tmp_path, outside the repo
        return str(path)


def scan_file(path: Path, *, shipped: bool | None = None) -> list[str]:
    """Scan one source file with every layer its scope allows. Planted
    files (tmp_path) pass shipped=True: a plant models a shipped file."""
    if shipped is None:
        shipped = _is_shipped(path)
    return _scan_lines(
        _prepare(path.read_text()),
        code=path.suffix != ".toml",
        shipped=shipped,
        display=_display(path),
    )


def scan_artifact_text(member: str, text: str) -> list[str]:
    """Scan one built-artifact member. A member is shipped by definition:
    every scope applies; .toml members respect the code scope."""
    return _scan_lines(
        _prepare(text),
        code=not member.endswith(".toml"),
        shipped=True,
        display=member,
    )


def _candidate_files() -> list[Path]:
    files = [p for root in SCAN_ROOTS for p in root.rglob("*") if p.is_file()]
    files += SCAN_FILES
    out = []
    for p in files:
        if p.suffix not in SCAN_SUFFIXES and p not in SHIPPED_FILES and p != REPO / ".gitignore":
            continue
        if "__pycache__" in p.parts:
            continue
        if p.resolve() == Path(__file__).resolve():
            continue
        rel = p.relative_to(REPO)
        if rel.parts[0] == "dev" and len(rel.parts) > 1 and rel.parts[1].startswith("fixtures"):
            continue
        out.append(p)
    return sorted(set(out))


def scan_all() -> list[str]:
    hits: list[str] = []
    for path in _candidate_files():
        hits.extend(scan_file(path))
    return hits


def test_scanned_tree_carries_no_local_work_refs() -> None:
    assert scan_all() == []


def test_internal_pattern_layer_loads() -> None:
    # a silently missing layer would degrade the gate without error
    local = load_local_layer()
    if local is None:
        pytest.skip("internal pattern layer absent (fresh clone): generic layer only")
    assert len(local["patterns"]) >= 6, local["patterns"]


def test_scanner_catches_planted_refs(tmp_path: Path) -> None:
    # Gate proof the check can fail: every generic reference kind is caught,
    # while the deliberate non-flags (spec dates, tracked fixture names) are
    # not.
    bad = tmp_path / "bad.py"
    bad.write_text(
        "# plan 12 subgoal SG3 section S1 assumption A8 note M5 decision D9\n"
        "# phase 1, milestone one, verified 2026-11-18\n"
        "# see commit deadbeef123 for the change\n"
        "X = 1\n"
    )
    got = scan_file(bad, shipped=True)
    names = {h.split(":")[0] for h in got}
    assert {
        "plan reference",
        "subgoal ID",
        "subgoal word",
        "section ID",
        "milestone ID",
        "assumption ID",
        "decision ID",
        "phase reference",
        "session date",
        "milestone word",
        "commit evidence",
    } <= names, names
    clean = tmp_path / "ok.py"
    clean.write_text(
        'PROTOCOL_VERSION = "2025-06-18"\n'
        "# the 2026-07-28 envelope and Fixture 26 ground truth\n"
        'Y = "2000-01-01"\n'
    )
    assert scan_file(clean, shipped=True) == []


def test_internal_layer_catches_its_own_samples(tmp_path: Path) -> None:
    # Each internal pattern is proven to fail on its sample, planted from the
    # local file itself — the shipped test never holds the vocabulary.
    local = load_local_layer()
    if local is None:
        pytest.skip("internal pattern layer absent (fresh clone): generic layer only")
    for name, _scope, _pattern in local["patterns"]:
        sample = local["samples"][name]
        planted = tmp_path / "planted.py"
        planted.write_text(f"# {sample}\nX = 1\n")
        got = scan_file(planted, shipped=True)
        assert any(h.startswith(f"{name}:") for h in got), (name, sample, got)
