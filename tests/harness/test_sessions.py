"""Tests for append-only JSONL tree sessions, checkpoints, forks, compaction, replay, and redaction."""

from __future__ import annotations

from pathlib import Path

from minisweagent.environments.local import LocalEnvironment
from minisweagent.harness.core import HarnessAgent
from minisweagent.harness.security import REDACTED_MARKER, SecretRedactor
from minisweagent.harness.sessions import SessionManager
from minisweagent.models.test_models import DeterministicModel, make_output


def test_session_persistence_tree_checkpoints_fork_and_replay(tmp_path: Path):
    sessions_dir = tmp_path / "sessions"
    sess = SessionManager.create(
        sessions_dir,
        cwd=tmp_path,
        profile="research",
        config_snapshot={"model": {"api_key": "sk-proj-1234567890abcdefghij", "name": "demo"}},
    )
    assert sess.header.config_snapshot["model"]["api_key"] == REDACTED_MARKER

    e_sys = sess.append_message({"role": "system", "content": "System"})
    e_u1 = sess.append_message({"role": "user", "content": "User 1"})
    cp = sess.checkpoint("before_branch", {"step": 1})
    e_a1 = sess.append_message({"role": "assistant", "content": "Branch A"})
    sess.append_custom("telemetry", {"ignored_by_llm": True})

    # Rewind to checkpoint and append Branch B without deleting Branch A from disk
    sess.rewind_to_checkpoint("before_branch")
    e_b1 = sess.append_message({"role": "assistant", "content": "Branch B"})
    sess.append_custom_message("skill_note", {"role": "user", "content": "Skill hint"})

    # Reload from JSONL disk
    assert sess.path is not None
    reloaded = SessionManager.load(sess.path)
    # Last appended line is custom_message on Branch B
    active_ids = [e.id for e in reloaded.get_active_branch()]
    assert e_sys.id in active_ids
    assert e_u1.id in active_ids
    assert cp.id in active_ids
    assert e_b1.id in active_ids
    assert e_a1.id not in active_ids

    reconstructed = reloaded.reconstruct_messages()
    contents = [m["content"] for m in reconstructed]
    assert contents == ["System", "User 1", "Branch B", "Skill hint"]

    # Non-destructive context_edit omits Branch B from LLM context while replay still sees it
    reloaded.append_context_edit(e_b1.id, None)
    assert [m["content"] for m in reloaded.reconstruct_messages()] == ["System", "User 1", "Skill hint"]
    assert any(e.id == e_b1.id for e in reloaded.replay())

    # Compaction preserves system message + summary + kept tail
    reloaded.append_compaction("Summary of U1", e_b1.id, tokens_before=200, tokens_after=80)
    compacted_msgs = reloaded.reconstruct_messages()
    assert compacted_msgs[0]["content"] == "System"
    assert "Summary of U1" in compacted_msgs[1]["content"]

    # Fork from Branch A into a new child session
    forked = reloaded.fork(e_a1.id, sessions_dir=sessions_dir)
    assert forked.header.parent_session == str(sess.path)
    assert [m["content"] for m in forked.reconstruct_messages()] == ["System", "User 1", "Branch A"]

    assert len(SessionManager.list_sessions(sessions_dir)) == 2


def test_session_export_import_and_redacted_trajectories(tmp_path: Path):
    sessions_dir = tmp_path / "sessions"
    sess = SessionManager.create(sessions_dir, cwd=tmp_path, profile="developer")
    agent = HarnessAgent(
        model=DeterministicModel(
            outputs=[
                make_output(
                    "check",
                    [{"command": "echo token=ghp_1234567890abcdefghij1234567890ab"}],
                ),
                make_output(
                    "done",
                    [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok"}],
                ),
            ]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        session_manager=sess,
    )
    info = agent.run("Run with secret output")
    assert info["exit_status"] == "Submitted"

    exported_jsonl = tmp_path / "share.jsonl"
    sess.export_session(exported_jsonl, redact=True)
    assert "ghp_1234567890" not in exported_jsonl.read_text(encoding="utf-8")

    imported_dir = tmp_path / "imported"
    imported = SessionManager.import_session(exported_jsonl, imported_dir, redact=True)
    assert imported.header.id == sess.header.id

    redactor = SecretRedactor()
    mini_traj = sess.export_trajectory("mini-swe-agent-1.1", redact=True)
    assert mini_traj["trajectory_format"] == "mini-swe-agent-1.1"
    assert redactor.contains_secret(mini_traj) is False

    atif_traj = sess.export_trajectory("atif", redact=True)
    assert atif_traj["schema_version"] == "ATIF-v1.2"
    assert atif_traj["final_metrics"]["total_steps"] >= 4
    assert redactor.contains_secret(atif_traj) is False
