"""Lifecycle tests for the local Substrate test double."""

from pathlib import Path

from tests.support.fake_substrate import FakeSubstrate

RUNNER_DIR = Path(__file__).resolve().parent.parent / "runner"


def test_fake_actor_workspace_is_removed_on_delete():
    adapter = FakeSubstrate(RUNNER_DIR / "runner.py", RUNNER_DIR / "agent.py")
    try:
        adapter.create_actor("workspace-test")
        workspace = Path(adapter._workspaces["workspace-test"])
        assert workspace.is_dir()

        adapter.delete_actor("workspace-test")

        assert not workspace.exists()
        assert "workspace-test" not in adapter._workspaces
    finally:
        adapter.close()
