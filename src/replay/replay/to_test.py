"""Turn a recorded run into a pytest file and its fixture."""

import os
from pathlib import Path

from replay.core.fold import fold
from replay.replay.recording import Expect, Recording, scrub, write_recording
from replay.replay.reexecute import called_tools
from replay.state_machine import RunStatus

_TEMPLATE = '''"""Regression test made from run {run_id}.

Expectations are in {name}.json: edit them to say what *should* happen.
"""

from pathlib import Path

from mock_llm.testing import mock_llm_client
from replay.replay.testing import assert_behaves, assert_plays_back

CASE = Path(__file__).with_name("{name}.json")


async def test_{name}_plays_back() -> None:
    """The engine still does with this history what it did then."""
    await assert_plays_back(CASE)


async def test_{name}_behaves() -> None:
    """The current agent still does what is expected."""
    async with mock_llm_client() as llm:  # use your provider's client here
        await assert_behaves(CASE, llm)
'''


def expectations(recording: Recording) -> Expect:
    """What the run did; for a run that did not succeed, that it should."""
    state = fold(recording.events)
    if state.status is not RunStatus.SUCCEEDED:
        return Expect()
    return Expect(output=state.output, tools=called_tools(list(recording.events)))


def write_test(
    recording: Recording, directory: Path, agent_file: Path | None = None
) -> tuple[Path, Path]:
    """Write `case_<id>.json` and `test_case_<id>.py` into `directory`."""
    recording.require_complete()
    name = f"case_{recording.run_id.replace('-', '')[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    clean = scrub(recording)
    clean = clean.model_copy(
        update={
            # From the cleaned copy: the answer may repeat a secret.
            "expect": expectations(clean),
            "agent_file": (
                Path(os.path.relpath(agent_file, directory)).as_posix()
                if agent_file
                else None
            ),
        }
    )
    fixture, test = directory / f"{name}.json", directory / f"test_{name}.py"
    write_recording(fixture, clean)
    test.write_text(
        _TEMPLATE.format(run_id=recording.run_id, name=name),
        encoding="utf-8",
        newline="\n",
    )
    return test, fixture
