import pytest

from replay.panel.views import _page


def test_demo_banner_only_in_public_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REPLAY_PUBLIC_PANEL", raising=False)
    assert (
        "Read-only demo" not in bytes(_page("problem.html", message="x").body).decode()
    )

    monkeypatch.setenv("REPLAY_PUBLIC_PANEL", "1")
    page = _page("problem.html", message="x")
    assert "Read-only demo" in bytes(page.body).decode()
    assert "no real LLM" not in bytes(page.body).decode()
    assert "default-src 'none'" in page.headers["content-security-policy"]
