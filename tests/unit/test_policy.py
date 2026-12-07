"""The permission table and the redaction rules. No Docker."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from replay.tools.policy import Decision, evaluate
from replay.tools.redact import REDACTED, clean_result, redact_arguments
from replay.tools.registry import SideEffect

ALLOW, DENY, ASK = Decision.ALLOW, Decision.DENY, Decision.REQUIRE_APPROVAL
DESTRUCTIVE_ASKS = [SideEffect.DESTRUCTIVE]


@pytest.mark.parametrize(
    ("allowed", "approval", "risk", "expected"),
    [
        # No allow-list: only tools without any effect.
        (None, DESTRUCTIVE_ASKS, SideEffect.NONE, ALLOW),
        (None, DESTRUCTIVE_ASKS, SideEffect.READ, DENY),
        (None, DESTRUCTIVE_ASKS, SideEffect.WRITE, DENY),
        (None, DESTRUCTIVE_ASKS, SideEffect.DESTRUCTIVE, DENY),
        (None, [], SideEffect.WRITE, DENY),
        (None, [], SideEffect.READ, DENY),
        # Listed.
        (["t"], DESTRUCTIVE_ASKS, SideEffect.NONE, ALLOW),
        (["t"], DESTRUCTIVE_ASKS, SideEffect.WRITE, ALLOW),
        (["t"], DESTRUCTIVE_ASKS, SideEffect.DESTRUCTIVE, ASK),
        (["t"], [], SideEffect.DESTRUCTIVE, ALLOW),
        (["t"], [SideEffect.WRITE], SideEffect.WRITE, ASK),
        # Not listed: no, however harmless.
        (["other"], DESTRUCTIVE_ASKS, SideEffect.NONE, DENY),
        ([], [], SideEffect.READ, DENY),
        # No such tool.
        (["t"], [], None, DENY),
        (None, [], None, DENY),
    ],
)
def test_policy_table(
    allowed: list[str] | None,
    approval: list[SideEffect],
    risk: SideEffect | None,
    expected: Decision,
) -> None:
    verdict = evaluate(allowed, approval, "t", risk)

    assert verdict.decision is expected
    assert verdict.reason  # every refusal says why


@given(
    st.none() | st.lists(st.sampled_from(["a", "b"])),
    st.lists(st.sampled_from(list(SideEffect))),
    st.sampled_from(["a", "b"]),
    st.sampled_from(list(SideEffect)),
)
def test_asking_for_approval_never_widens_permission(
    allowed: list[str] | None,
    approval: list[SideEffect],
    name: str,
    risk: SideEffect,
) -> None:
    without = evaluate(allowed, [], name, risk).decision
    verdict = evaluate(allowed, approval, name, risk).decision

    # Approval rules can only turn "allow" into "ask", never "deny" into more.
    assert (without is DENY) == (verdict is DENY)


def test_secrets_are_hidden_by_name_and_by_shape() -> None:
    arguments = {
        "to": "a@example.test",
        "api_key": "abc",
        "nested": [{"Password": "hunter2"}],
        "note": "use Bearer abcdefghijklmnop please",
    }

    assert redact_arguments(arguments) == {
        "to": "a@example.test",
        "api_key": REDACTED,
        "nested": [{"Password": REDACTED}],
        "note": f"use Bearer {REDACTED} please",
    }
    assert arguments["api_key"] == "abc"  # a copy: the tool gets the real one


def test_results_are_cleaned_and_cut() -> None:
    assert clean_result("a\x00b") == "a�b"
    assert clean_result("key sk-abcdefghijklmnopqrst") == f"key {REDACTED}"
    cut = clean_result("x" * 50, limit=10)
    assert cut.startswith("x" * 10 + "\n[cut: 40")
