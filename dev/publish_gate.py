"""Publish gate for the README's repo links (runs at publish time, not in
make ci).

The README links every docs/ page through a full repo URL that carries a
placeholder owner (github.com/OWNER) until the remote exists. At the
moment the remote is approved, apply REPLACEMENTS to README.md in one
pass, then run this gate:

    uv run pytest -q dev/publish_gate.py

It fails while a placeholder shape is present, so a README cannot ship
public with an owner nobody can click. The first test also keeps every
docs/ pointer in the full-repo-link form (a bare or relative path leaks
as a failure).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).parent.parent
PLACEHOLDER = "https://github.com/OWNER/pactus-chain-mcp"

# The one-pass replacement list: the single edit to make in README.md
# when the remote exists (replace every occurrence of the key with its
# value). This file is the home of that list.
REPLACEMENTS: dict[str, str] = {
    "https://github.com/OWNER/pactus-chain-mcp": "https://github.com/pactus-chain-mcp/Pactus-Chain-MCP",
}

DOC_PATH = re.compile(r"\bdocs/[A-Za-z0-9._-]+\.md\b")
DOC_LINK = re.compile(r"\]\((https?://[^)\s]+/docs/[A-Za-z0-9._-]+\.md)\)")

# State-of-work notes that are true today and false at publish: the gate
# fails while any of them is present, so a publish pass cannot ship them.
PUBLISH_MUST_BE_GONE: dict[str, tuple[str, ...]] = {
    "README.md": (
        "coming with the release",
        "planned, not published",
        "pending a re-install test",
    ),
    "docs/windows.md": (
        "pending a re-install test",
        "extension pointed at mainnet",
        "the uvx line is not published",
    ),
    "docs/security.md": (
        "extension pointed at mainnet",
        "the uvx line is not published",
    ),
    "docs/agents.md": ("Not yet released",),
}


def _readme() -> str:
    return (REPO / "README.md").read_text()


def test_docs_pointers_are_full_repo_links() -> None:
    # Every docs/ pointer in the README must sit inside a full repo URL
    # link: the set of plain paths and the set of linked paths must match.
    text = _readme()
    plain = set(DOC_PATH.findall(text))
    linked = {"docs/" + url.rsplit("/docs/", 1)[1] for url in DOC_LINK.findall(text)}
    assert plain, "no docs/ pointers in the README — the scanner broke"
    assert plain == linked, (
        f"docs/ pointers not in the full-repo-link form: {sorted(plain - linked)}"
    )


def test_replacement_list_covers_the_placeholder_shapes() -> None:
    # A link that still looks like a placeholder must be a key of the
    # replacement list, so the one-pass edit cannot miss a shape.
    urls = DOC_LINK.findall(_readme())
    for url in urls:
        # The agreed link form is <repo>/blob/main/docs/<page>.md; the
        # repo part is what the replacement list keys on.
        base = url.rsplit("/blob/main/docs/", 1)[0]
        if "OWNER" in base or "REPLACE_WITH" in base:
            assert base in REPLACEMENTS, f"placeholder shape not covered: {base}"


def test_readme_carries_no_placeholder_owner() -> None:
    # The publish assertion: run after the one-pass replacement, at
    # publish time. Fails while the placeholder owner is in the README.
    text = _readme()
    assert "OWNER" not in text, (
        "the README still carries the placeholder owner: apply "
        "REPLACEMENTS in dev/publish_gate.py first"
    )
    assert "REPLACE_WITH" not in text, (
        "the README carries the unfilled replacement value: run the "
        "one-pass edit with the real remote owner"
    )


def test_no_state_of_work_notes_at_publish() -> None:
    # Fails today by design: the download link, the publish state of the
    # uvx line and the re-install note are all true for now and must be
    # resolved or removed in the publish pass.
    for rel, phrases in PUBLISH_MUST_BE_GONE.items():
        text = (REPO / rel).read_text()
        for phrase in phrases:
            assert phrase not in text, f"{rel} still carries the publish-time note: {phrase!r}"
