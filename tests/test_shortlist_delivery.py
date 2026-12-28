"""Synthetic process and pipe checks for bounded shortlist delivery."""
import json
import os
import multiprocessing
import time
import threading
from pathlib import Path

import pytest

from paulsha_hippo.hooks import _shortlist_common as SC


def _seed(root: Path):
    from paulsha_hippo.moc import search
    note = root / "knowledge" / "proj" / "a.md"
    note.parent.mkdir(parents=True)
    note.write_text(
        "---\nmemory_layer: knowledge\nslice_id: sl-aaaaaaaaaaaaaaaa\nproject: proj\n"
        "title: SerialWrap\ncaptured_at: '2026-06-29T00:00:00Z'\n---\nUART framing applies.\n",
        encoding="utf-8")
    search.build_index(root, link_weights={})


def _enable(monkeypatch):
    from paulsha_hippo import runtime_flags
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")
    monkeypatch.setattr(SC, "load_flags", lambda: runtime_flags.HygieneFlags(bounded_delivery=True))
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_VERSION", "1")
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT", "1")
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS", "1")
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_FIFO", "1")
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS", "5")


def test_emit_shortlist_reserves_then_records_only_after_complete_write(tmp_path, monkeypatch):
    _enable(monkeypatch)
    _seed(tmp_path)
    rfd, wfd = os.pipe()
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-delivery", "/x",
                                   "SerialWrap UART", encode=SC.envelope_encoder_for_tool("claude-code"), fd=wfd)
        os.close(wfd)
        wfd = -1
        wire = os.read(rfd, 8192)
    finally:
        os.close(rfd)
        if wfd >= 0:
            os.close(wfd)
    assert result.status == "emitted"
    assert json.loads(wire)["hookSpecificOutput"]["additionalContext"]
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert event["attempt_id"] == result.attempt_id
    assert event["offered"][0]["sl_id"] == "sl-aaaaaaaaaaaaaaaa"


def test_epipe_releases_reservation_without_ghost_offer(tmp_path, monkeypatch):
    _enable(monkeypatch)
    _seed(tmp_path)
    rfd, wfd = os.pipe()
    os.close(rfd)
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-epipe", "/x",
                                   "SerialWrap UART", encode=SC.envelope_encoder_for_tool("claude-code"), fd=wfd)
    finally:
        os.close(wfd)
    assert result.status == "not_emitted"
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()


def test_regular_fd_fails_closed_before_reservation(tmp_path, monkeypatch):
    _enable(monkeypatch)
    _seed(tmp_path)
    with (tmp_path / "stdout.txt").open("wb") as output:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-file", "/x",
                                   "SerialWrap UART", encode=lambda _: b"wire\n", fd=output.fileno())
    assert result.status == "empty"
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()
    assert not list((tmp_path / "runtime/wakeup/delivery").glob("*.json"))


def test_invalid_fd_probe_fails_closed_before_reservation(tmp_path, monkeypatch):
    _enable(monkeypatch); _seed(tmp_path)
    result = SC.emit_shortlist(tmp_path, "claude-code", "sid-bad-fd", "/x",
        "SerialWrap UART", encode=lambda _: b"wire\n", fd=-1)
    assert result.status == "empty"
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()
    assert not list((tmp_path / "runtime/wakeup/delivery").glob("*.json"))


def test_unbuffered_stdout_fileio_is_accepted(tmp_path, monkeypatch):
    """python -u exposes FileIO directly as stdout.buffer (without .raw)."""
    _enable(monkeypatch); _seed(tmp_path)
    import io
    real_stdout = __import__("sys").stdout
    # Model the exact -u wrapper shape while fd 1 is a genuine pipe.
    rfd, wfd = os.pipe()
    saved_stdout_fd = os.dup(1)
    try:
        os.dup2(wfd, 1)
        monkeypatch.setattr("sys.stdout", type("Stdout", (), {"buffer": io.FileIO(1, "wb", closefd=False)})())
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-unbuffered", "/x",
            "SerialWrap UART", encode=lambda _: b"wire\n", fd=1,
            writer=lambda data: len(data))
        assert result.status == "emitted"
    finally:
        monkeypatch.setattr("sys.stdout", real_stdout)
        os.dup2(saved_stdout_fd, 1)
        os.close(saved_stdout_fd)
        os.close(rfd); os.close(wfd)


def test_unknown_suppresses_across_flag_off(tmp_path, monkeypatch):
    _enable(monkeypatch)
    _seed(tmp_path)
    def partial(data):
        return os.write(wfd, data[:1])
    rfd, wfd = os.pipe()
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-unknown", "/x",
                                   "SerialWrap UART", encode=lambda _: b"wire\n", fd=wfd,
                                   writer=partial)
        assert result.status == "unknown"
    finally:
        os.close(rfd)
        os.close(wfd)
    from paulsha_hippo import runtime_flags
    monkeypatch.setattr(SC, "load_flags", lambda: runtime_flags.HygieneFlags(bounded_delivery=False))
    assert SC.build_shortlist_and_record(tmp_path, "claude-code", "sid-unknown", "/x", "SerialWrap UART") == ""
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()


def test_two_writers_same_session_only_one_reserves(tmp_path, monkeypatch):
    _enable(monkeypatch)
    _seed(tmp_path)
    entered, release = threading.Event(), threading.Event()
    rfd1, wfd1 = os.pipe()
    rfd2, wfd2 = os.pipe()
    outcomes = []
    def slow_write(data):
        entered.set()
        assert release.wait(5)
        return os.write(wfd1, data)
    first = threading.Thread(target=lambda: outcomes.append(SC.emit_shortlist(
        tmp_path, "claude-code", "sid-race", "/x", "SerialWrap UART",
        encode=lambda _: b"x\n", fd=wfd1, writer=slow_write)))
    first.start()
    assert entered.wait(5)
    outcomes.append(SC.emit_shortlist(tmp_path, "claude-code", "sid-race", "/x",
                     "SerialWrap UART", encode=lambda _: b"y\n", fd=wfd2))
    release.set()
    first.join(timeout=5)
    os.close(wfd1); os.close(wfd2)
    os.close(rfd1); os.close(rfd2)
    assert sorted(o.status for o in outcomes) == ["emitted", "empty"]


def test_reservation_permissions_and_expiry_becomes_unknown(tmp_path, monkeypatch):
    _enable(monkeypatch); _seed(tmp_path)
    rfd, wfd = os.pipe()
    def blocked(_):
        state = SC._delivery_state_path(tmp_path, "claude-code", "sid-expire")
        assert state.exists() and state.stat().st_mode & 0o777 == 0o600
        value = json.loads(state.read_text()); value["deadline"] = time.time() - 1
        SC._write_delivery_state(state, value)
        return len(_)
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-expire", "/x",
                                   "SerialWrap UART", encode=lambda _: b"x\n", fd=wfd,
                                   writer=blocked)
    finally:
        os.close(rfd); os.close(wfd)
    assert result.status == "unknown"
    assert SC.delivery_suppressed(tmp_path, "claude-code", "sid-expire")


def test_read_before_offer_is_recorded_without_backdating(tmp_path, monkeypatch):
    _enable(monkeypatch); _seed(tmp_path)
    usage = tmp_path / "runtime/ledger/memory_usage.jsonl"
    usage.parent.mkdir(parents=True)
    usage.write_text(json.dumps({"tool": "claude-code", "session_id": "sid-timing",
                                 "source": "read", "sl_id": "sl-aaaaaaaaaaaaaaaa",
                                 "path": str(tmp_path / "knowledge/proj/a.md"),
                                 "ts": "2020-01-01T00:00:00+00:00"}) + "\n")
    rfd, wfd = os.pipe()
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-timing", "/x",
                                   "SerialWrap UART", encode=lambda _: b"x\n", fd=wfd)
    finally:
        os.close(rfd); os.close(wfd)
    assert result.status == "emitted"
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert event["timing_race"] == "read_before_offer"
    assert event["ts"] > "2020-01-01T00:00:00+00:00"


def test_unrelated_prior_read_does_not_mark_offer_race(tmp_path, monkeypatch):
    _enable(monkeypatch); _seed(tmp_path)
    usage = tmp_path / "runtime/ledger/memory_usage.jsonl"
    usage.parent.mkdir(parents=True)
    usage.write_text(json.dumps({"tool": "claude-code", "session_id": "sid-prior",
        "source": "read", "sl_id": "sl-unrelated", "path": "/unrelated",
        "ts": "2020-01-01T00:00:00+00:00"}) + "\n")
    rfd, wfd = os.pipe()
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-prior", "/x",
            "SerialWrap UART", encode=lambda _: b"x\n", fd=wfd)
    finally:
        os.close(rfd); os.close(wfd)
    assert result.status == "emitted"
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert "timing_race" not in event


def test_offered_slice_read_before_ledger_commit_marks_race_without_backdating(tmp_path, monkeypatch):
    _enable(monkeypatch); _seed(tmp_path)
    rfd, wfd = os.pipe()
    def interleaved_write(data):
        os.write(wfd, data)
        usage = tmp_path / "runtime/ledger/memory_usage.jsonl"
        usage.parent.mkdir(parents=True)
        usage.write_text(json.dumps({"tool": "claude-code", "session_id": "sid-interleaved",
            "source": "read", "sl_id": "sl-aaaaaaaaaaaaaaaa",
            "path": str(tmp_path / "knowledge/proj/a.md"),
            "ts": "2020-01-01T00:00:00+00:00"}) + "\n")
        return len(data)
    try:
        result = SC.emit_shortlist(tmp_path, "claude-code", "sid-interleaved", "/x",
            "SerialWrap UART", encode=lambda _: b"x\n", fd=wfd, writer=interleaved_write)
    finally:
        os.close(rfd); os.close(wfd)
    assert result.status == "emitted"
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert event["timing_race"] == "read_before_offer"
    assert event["ts"] != "2020-01-01T00:00:00+00:00"


def _crash_worker(root, phase, marker_fd, write_fd):
    def stop_at(target):
        if target == phase:
            os.write(marker_fd, (target + "\n").encode())
            while True:
                time.sleep(1)
    SC._delivery_phase_hook = stop_at
    SC.emit_shortlist(Path(root), "claude-code", "sid-crash", str(Path(root) / "proj"),
                      "SerialWrap UART", encode=lambda _: b'{"additionalContext":"x"}\n',
                      fd=write_fd)


@pytest.mark.parametrize("phase", ["before_reserve", "before_output", "before_ledger", "before_map"])
def test_crash_matrix_real_process_and_pipe(tmp_path, monkeypatch, phase):
    _enable(monkeypatch)
    _seed(tmp_path)
    marker_r, marker_w = os.pipe()
    read_fd, write_fd = os.pipe()
    ctx = multiprocessing.get_context("fork")
    proc = ctx.Process(target=_crash_worker, args=(str(tmp_path), phase, marker_w, write_fd))
    proc.start()
    os.close(marker_w)
    os.close(write_fd)
    try:
        assert os.read(marker_r, 128).strip() == phase.encode()
        proc.terminate()
        proc.join(timeout=5)
    finally:
        os.close(marker_r)
        os.close(read_fd)
    state_dir = tmp_path / "runtime/wakeup/delivery"
    state_files = list(state_dir.glob("*.json")) if state_dir.exists() else []
    ledger = tmp_path / "runtime/ledger/offered.jsonl"
    ledger_rows = ledger.read_text().splitlines() if ledger.exists() else []
    map_file = SC._offered_map_path(tmp_path, "claude-code", "sid-crash")
    assert bool(state_files) == (phase != "before_reserve")
    assert bool(ledger_rows) == (phase == "before_map")
    assert not map_file.exists()
    if phase == "before_map":
        assert SC.delivery_suppressed(tmp_path, "claude-code", "sid-crash") is False
        assert map_file.exists()
