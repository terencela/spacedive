"""One instance: a pid reused by another program after a crash is not Spacedive, so `stop` never targets it."""
import os

from spacedive import config, single


def test_reused_pid_is_not_running(tmp_path):
    f = tmp_path / "spacedive.pid"
    single.remember(f)
    assert single.live_pid(f) == os.getpid() and single.already_running(f) is False
    # after a crash the pid now belongs to another program (here: our parent, which started at another time)
    f.write_text(str(os.getppid()))
    (tmp_path / "spacedive.pid.id").write_text("Thu Jan  1 00:00:00 1970")
    assert single.live_pid(f) is None and single.already_running(f) is False


def test_same_process_is_running(tmp_path):
    f = tmp_path / "spacedive.pid"
    f.write_text(str(os.getppid()))
    (tmp_path / "spacedive.pid.id").write_text(single._started(os.getppid()))
    assert single.already_running(f) is True


def test_stale_pid_file_is_removed_before_stop_reads_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    f = tmp_path / "runtime" / "spacedive.pid"
    f.parent.mkdir()
    f.write_text(str(os.getppid()))
    (f.parent / "spacedive.pid.id").write_text("Thu Jan  1 00:00:00 1970")
    assert single.pid_file() == f and not f.exists() and not (f.parent / "spacedive.pid.id").exists()


def test_forget_removes_both_files(tmp_path):
    f = tmp_path / "spacedive.pid"
    single.remember(f)
    single.forget(f)
    assert not f.exists() and not (tmp_path / "spacedive.pid.id").exists()


def test_stop_skips_a_reused_pid_in_any_pid_file(tmp_path, monkeypatch):
    from spacedive import control

    f = tmp_path / "old.pid"
    f.write_text(str(os.getppid()))
    (tmp_path / "old.pid.id").write_text("Thu Jan  1 00:00:00 1970")  # another program owns that number now
    monkeypatch.setattr(control, "pid_files", lambda: [f])
    monkeypatch.setattr(control, "_pgrep", lambda pat: [])
    monkeypatch.setattr(control, "helper_patterns", lambda: [])
    monkeypatch.setattr(control, "MAIN_PATTERNS", [])
    assert control.find_running()["main"] == []
