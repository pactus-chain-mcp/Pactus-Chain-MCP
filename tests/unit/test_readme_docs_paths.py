"""The README names the docs/ pages in plain text (no relative
hyperlinks: on PyPI the README renders without the repo, where a relative
link would resolve against the PyPI page and 404). Every named path must
exist on disk — a renamed or dropped docs page would otherwise break the
README silently."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).parent.parent.parent
README = REPO / "README.md"
DOC_PATH = re.compile(r"\bdocs/[A-Za-z0-9._-]+\.md\b")


def test_readme_names_only_existing_docs_paths() -> None:
    named = set(DOC_PATH.findall(README.read_text()))
    assert named, "no docs/ paths named in the README — the scanner broke"
    missing = [p for p in sorted(named) if not (REPO / p).is_file()]
    assert missing == [], f"the README names docs paths that do not exist: {missing}"


def test_docs_page_count_matches_the_links_page() -> None:
    # The Links section is the index of docs/: every docs page on disk is
    # reachable from the README, so a new page cannot ship unlinked.
    linked = set(DOC_PATH.findall(README.read_text()))
    on_disk = {f"docs/{p.name}" for p in (REPO / "docs").glob("*.md")}
    assert on_disk <= linked, f"docs pages the README never names: {sorted(on_disk - linked)}"
