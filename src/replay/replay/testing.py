"""What generated regression tests call."""

from pathlib import Path

from replay.llm.client import LLMClient
from replay.replay.diff import compare
from replay.replay.playback import play_back
from replay.replay.recording import Expect, read_recording, with_agent_file
from replay.replay.reexecute import reexecute
from replay.replay.scorers import score


async def assert_plays_back(case: Path) -> None:
    await play_back(read_recording(case))


async def assert_behaves(case: Path, llm: LLMClient) -> None:
    recording = read_recording(case)
    config = recording.config()
    if recording.agent_file:
        agent_file = case.parent / recording.agent_file
        config = with_agent_file(recording.agent_def, agent_file)
    run = await reexecute(recording, llm, config)
    failed = [s for s in score(run, recording.expect or Expect()) if not s.passed]
    if failed:
        details = "\n".join(f"{s.name}: {s.detail}" for s in failed)
        difference = compare(recording.events, run.events).render()
        raise AssertionError(f"{details}\n\n{difference}")
