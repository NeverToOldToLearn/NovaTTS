"""Tests for the raw clipboard logger."""

from novatts.adapters.rawclipboard import RawClipboardLogger


def test_logs_full_raw_text(tmp_path):
    path = tmp_path / "clipboard_raw.log"
    logger = RawClipboardLogger(path, enabled=True)
    logger.log_entry("Rick: Aaaah, hmm, okay.", "OK")
    logger.log_entry("aaaaaaaah", "BLOCKED:too_short")

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    # Format: <timestamp>  <status>  <raw>
    assert lines[0].endswith("  OK  Rick: Aaaah, hmm, okay.")
    assert lines[1].endswith("  BLOCKED:too_short  aaaaaaaah")


def test_disabled_writes_nothing(tmp_path):
    path = tmp_path / "clipboard_raw.log"
    RawClipboardLogger(path, enabled=False).log_entry("Hello.", "OK")
    assert not path.exists()


def test_clear_empties_but_keeps_file(tmp_path):
    path = tmp_path / "clipboard_raw.log"
    logger = RawClipboardLogger(path, enabled=True)
    logger.log_entry("Rick: okay.", "OK")
    assert path.exists()
    logger.clear()
    # GUI "Open log" must still work immediately after a clear.
    assert path.exists()
    assert path.read_text(encoding="utf-8") == ""
    # Later captures append to the same file without restarting.
    logger.log_entry("Rick: again.", "OK")
    assert path.read_text(encoding="utf-8").endswith("  OK  Rick: again.\n")
    # clear on a missing file creates an empty one.
    path.unlink()
    logger.clear()
    assert path.exists() and path.read_text(encoding="utf-8") == ""
