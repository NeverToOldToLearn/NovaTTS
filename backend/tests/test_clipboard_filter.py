"""Raw-line blacklist vs. the parser: don't rewrite a line the parser nails.

A VN that keeps day/time HUD on the clipboard sends captures like
``0: 45: DAY 1: Tuesday 14 - Morning: 0: CAS: ...``. The parser skips the
junk segments and finds CAS, but the raw-mode blacklist used to run first
and delete the digits, turning ``DAY 1:`` into ``DAY :`` -- a perfectly
valid speaker that then swallowed the real line.
"""

from __future__ import annotations

from novatts.adapters.clipboard import ClipboardAdapter
from novatts.blacklist import Blacklist

USER_PRESETS = ["Digits (0-9)", "Days of Week", "Time of Day"]

HUD = "0: 45: DAY 1: Tuesday 14 - Morning: 0:"


def _adapter(tmp_path, monkeypatch) -> ClipboardAdapter:
    monkeypatch.setattr("novatts.config.settings.blacklist_file", tmp_path / "blacklist.json", raising=False)
    monkeypatch.setattr("novatts.config.settings.clipboard_raw_log", tmp_path / "clipboard_raw.log", raising=False)
    monkeypatch.setattr("novatts.config.settings.log_raw_clipboard", False, raising=False)
    bl = Blacklist()
    bl.set(custom_words=[], enabled_presets=USER_PRESETS)
    return ClipboardAdapter(on_dialogue=lambda dialogue: None, blacklist=bl)


def test_parseable_hud_line_is_left_for_the_parser(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = f"{HUD} CAS: Look for strange behaviors."
    assert adapter._apply_blacklist(raw) == raw
    dialogue = adapter.parser.parse(adapter._apply_blacklist(raw))
    assert dialogue.speaker == "CAS"
    assert dialogue.text == "Look for strange behaviors."


def test_parseable_hud_line_with_jon(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = f"{HUD} Jon: That's vague, to say the least..."
    dialogue = adapter.parser.parse(adapter._apply_blacklist(raw))
    assert dialogue.speaker == "Jon"
    assert dialogue.text == "That's vague, to say the least..."


def test_hud_only_line_does_not_invent_a_day_speaker(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    filtered = adapter._apply_blacklist("DAY 1: Gallery")
    assert filtered == "Gallery"
    assert adapter.parser.parse(filtered).speaker is None


def test_name_blank_line_text_is_resolved_before_blacklist(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = "Gia\n\nNow this is something I would put into my room."
    normalized = adapter._normalize_two_line(raw)
    assert normalized == "Gia: Now this is something I would put into my room."
    dialogue = adapter.parser.parse(adapter._apply_blacklist(normalized))
    assert dialogue.speaker == "Gia"
    assert dialogue.text == "Now this is something I would put into my room."


def test_text_blank_line_name_is_resolved_too(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = "Why only mine? Your collection is there too.\n\nAaron"
    assert adapter._normalize_two_line(raw) == "Aaron: Why only mine? Your collection is there too."


def test_two_line_normalizer_keeps_plain_narration(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = "A long narration paragraph.\n\nAnd a second one with no speaker."
    assert adapter._normalize_two_line(raw) == raw
    # Short dialogue fragments must not be mistaken for the *name*: "No."
    # and "What?!" are still dialogue spoken by the name on the first line.
    assert adapter._normalize_two_line("Gia\n\nNo.") == "Gia: No."
    assert adapter._normalize_two_line("Gia\n\nWhat?!") == "Gia: What?!"


# ----------------------------------------------------------------------
# Ren'Py play-time HUD clock (the "Playtime: 27m" say-screen readout)
# ----------------------------------------------------------------------


def _pipeline(adapter: ClipboardAdapter, raw: str) -> str:
    """Apply the ``_tick`` text-shaping order: clock strip -> reshape -> blacklist."""
    current = adapter._strip_playtime_clock(raw)
    current = adapter._normalize_two_line(current)
    return adapter._apply_blacklist(current)


def test_playtime_clock_before_dialogue_is_stripped(tmp_path, monkeypatch):
    """Ren'Py clipboard accessibility copies the say screen's play-time clock
    next to the dialogue (``Playtime: 27m\\nRick: Sorry.``). Without the strip
    "Playtime" passes the speaker heuristics and swallows the real line --
    the "2nd line never gets read" bug."""
    adapter = _adapter(tmp_path, monkeypatch)
    dialogue = adapter.parser.parse(_pipeline(adapter, "Playtime: 27m\nRick: Sorry."), source="renpy")
    assert dialogue.speaker == "Rick"
    assert dialogue.text == "Sorry."


def test_playtime_clock_after_dialogue_is_stripped(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    dialogue = adapter.parser.parse(_pipeline(adapter, "Rick: Sorry.\nPlaytime: 27m"), source="renpy")
    assert dialogue.speaker == "Rick"
    assert dialogue.text == "Sorry."


def test_playtime_clock_value_variants(tmp_path, monkeypatch):
    # A game's ``format_play_time`` readout: "<1m" (no closing bracket!),
    # "27m" and "1h 05m" -- glued or on their own line.
    adapter = _adapter(tmp_path, monkeypatch)
    assert adapter._strip_playtime_clock("Playtime: <1m\nRick: Hi") == "Rick: Hi"
    assert adapter._strip_playtime_clock("Playtime: 1h 05m\nHeidi: Oh yes!") == "Heidi: Oh yes!"
    assert adapter._strip_playtime_clock("Playtime: 27m Rick: Hi") == "Rick: Hi"


def test_clock_only_capture_is_dropped(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    assert _pipeline(adapter, "Playtime: 27m").strip() == ""


def test_plain_lines_are_untouched(tmp_path, monkeypatch):
    adapter = _adapter(tmp_path, monkeypatch)
    raw = "Rick: Hello there"
    assert adapter._strip_playtime_clock(raw) == raw


def test_strip_can_be_disabled(tmp_path, monkeypatch):
    """``strip_renpy_accessibility=False`` restores the raw behaviour."""
    monkeypatch.setattr("novatts.config.settings.strip_renpy_accessibility", False, raising=False)
    adapter = _adapter(tmp_path, monkeypatch)
    raw = "Playtime: 27m\nRick: Sorry."
    assert adapter._strip_playtime_clock(raw) == raw
