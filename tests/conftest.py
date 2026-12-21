import pytest

from refund_check import config


@pytest.fixture(autouse=True)
def _ai_log_to_tmp(tmp_path, monkeypatch):
    """Tests never write to the real logs/ folder."""
    monkeypatch.setattr(config, "AI_LOG_FILE", tmp_path / "ai_calls.jsonl")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
