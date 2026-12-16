"""The audit log and its head file are readable by this user only (spacedive/audit.py)."""
from __future__ import annotations

import stat

from spacedive import audit


def test_audit_files_are_private(tmp_path):
    path = tmp_path / "runs" / "audit.jsonl"
    audit.append(path, {"kind": "click", "label": "Next"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(audit.head_path(path).stat().st_mode) == 0o600


def test_an_older_open_file_is_tightened(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text("")
    path.chmod(0o644)
    audit.append(path, {"kind": "click", "label": "Next"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert audit.verify(path) == (True, 0)
