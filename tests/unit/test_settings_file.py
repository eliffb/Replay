from pathlib import Path

import pytest

from replay.settings import env


def test_value_comes_from_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "key"
    secret.write_text("sk-from-file" + chr(10), encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env")
    monkeypatch.setenv("ANTHROPIC_API_KEY_FILE", str(secret))

    assert env("ANTHROPIC_API_KEY", "") == "sk-from-file"


def test_the_plain_variable_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_SETTING", "plain")
    monkeypatch.setenv("SOME_SETTING_FILE", "")

    assert env("SOME_SETTING", "") == "plain"


def test_unreadable_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_SETTING_FILE", str(tmp_path / "missing"))

    with pytest.raises(ValueError, match="SOME_SETTING_FILE"):
        env("SOME_SETTING", "")
