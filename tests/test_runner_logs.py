"""Runner transcript endpoint helpers: no HTTP server, no microVM."""

from pathlib import Path

import pytest

from runner import runner as runner_module


def test_read_log_returns_complete_lines_and_offsets(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "TMP_DIR", str(tmp_path))
    path = tmp_path / "goose.jsonl"
    first = b'{"type":"message","message":{"role":"assistant"}}\n'
    second = b'{"type":"complete","total_tokens":1}\n'
    path.write_bytes(first + second)

    data, offset = runner_module.read_log("goose", 0)
    assert data == first + second
    assert offset == len(first) + len(second)

    data, offset = runner_module.read_log("goose", len(first))
    assert data == second
    assert offset == len(first) + len(second)

    assert runner_module.read_log("goose", offset) == (b"", offset)


def test_read_log_handles_missing_file_and_bad_name(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "TMP_DIR", str(tmp_path))
    assert runner_module.read_log("err", 0) == (b"", 0)
    with pytest.raises(ValueError):
        runner_module.read_log("../etc/passwd", 0)


def test_read_log_resets_an_offset_past_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "TMP_DIR", str(tmp_path))
    path = tmp_path / "goose.jsonl"
    path.write_bytes(b"line\n")
    assert runner_module.read_log("goose", 999) == (b"line\n", 5)
