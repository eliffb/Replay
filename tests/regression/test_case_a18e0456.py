"""Regression test made from run a18e0456-313f-4d23-a0f9-0178a2709fbb.

Expectations are in case_a18e0456.json: edit them to say what *should* happen.
"""

from pathlib import Path

from mock_llm.testing import mock_llm_client
from replay.replay.testing import assert_behaves, assert_plays_back

CASE = Path(__file__).with_name("case_a18e0456.json")


async def test_case_a18e0456_plays_back() -> None:
    """The engine still does with this history what it did then."""
    await assert_plays_back(CASE)


async def test_case_a18e0456_behaves() -> None:
    """The current agent still does what is expected."""
    async with mock_llm_client() as llm:  # use your provider's client here
        await assert_behaves(CASE, llm)
