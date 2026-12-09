"""The README names the tests that back its claims; the names must be real."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")

# `path/to/test_x.py::test_name`, or a bare `::test_name` that continues the
# file of the reference before it.
REFERENCE = re.compile(r"`((?:tests/[\w/]+\.py)?)::(\w+)`")


def _references() -> list[tuple[str, str]]:
    found = []
    current = ""
    for path, name in REFERENCE.findall(README):
        current = path or current
        found.append((current, name))
    return found


def test_the_readme_names_tests() -> None:
    # A change to the regular expression must not make the check pass by
    # finding nothing.
    assert len(_references()) >= 20


def test_every_test_the_readme_names_exists() -> None:
    missing = []
    for path, name in _references():
        file = ROOT / path
        if not path or not file.is_file():
            missing.append(f"{path or '(no file)'}::{name}")
        else:
            pattern = rf"^\s*(?:async )?def {name}\("
            if not re.search(pattern, file.read_text("utf-8"), re.M):
                missing.append(f"{path}::{name}")
    assert not missing, missing


def test_every_file_the_readme_links_exists() -> None:
    links = re.findall(r"\]\(((?!https?://|#)[^)\s]+)\)", README)
    missing = [link for link in links if not (ROOT / link.split("#")[0]).exists()]
    assert not missing, missing
