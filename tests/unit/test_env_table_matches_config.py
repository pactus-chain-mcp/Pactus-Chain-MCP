"""Doc/manifest drift backstop: the docs/tools.md settings table,
.env.example and the variables config.py reads must name exactly the same
set — a var added to the code but not documented (or the reverse) fails
the gate.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).parent.parent.parent
SETTINGS_TABLE = REPO / "docs" / "tools.md"
ENV_EXAMPLE = REPO / ".env.example"
CONFIG_SRC = REPO / "src" / "pactus_chain_mcp" / "config.py"
ENV_VAR = re.compile(r"PACTUS_[A-Z0-9_]+")


def _settings_table_vars() -> set[str]:
    vars_found: set[str] = set()
    in_table = False
    for line in SETTINGS_TABLE.read_text().splitlines():
        if in_table:
            if not line.startswith("|"):
                break
            vars_found.update(ENV_VAR.findall(line))
        elif line.startswith("|") and "Variable" in line:
            in_table = True
    return vars_found


def _config_vars() -> set[str]:
    return set(ENV_VAR.findall(CONFIG_SRC.read_text()))


def test_env_table_matches_config() -> None:
    table = _settings_table_vars()
    code = _config_vars()
    assert code, "no env vars found in config.py — the scanner broke"
    assert table, "no env vars found in the settings table — the scanner broke"
    assert table - code == set(), (
        f"settings table names vars config.py does not read: {sorted(table - code)}"
    )
    assert code - table == set(), (
        f"config.py reads vars missing from the settings table: {sorted(code - table)}"
    )


def test_env_example_matches_config() -> None:
    example = set(ENV_VAR.findall(ENV_EXAMPLE.read_text()))
    code = _config_vars()
    assert example == code, (
        ".env.example and config.py name different vars: "
        f"example-only={sorted(example - code)} code-only={sorted(code - example)}"
    )
