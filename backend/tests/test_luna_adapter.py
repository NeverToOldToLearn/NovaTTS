"""Diagnostics reported by the Luna websocket adapter.

The GUI's Luna card reads :meth:`LunaAdapter.state`; these tests pin the
counters it relies on (received frames, dropped captures, seen speaker names,
last parsed line) without starting a listener thread or a websocket.
"""

from __future__ import annotations

from novatts.adapters.luna import LunaAdapter
from novatts.main import NovaApp
from novatts.models import Dialogue

TAGGED = "<WordWrap>\n<\\c[2]Man>\\c[0]Tch! If I ever see you again...\n<WordWrap>\\da[10]"
NAMELESS = "<WordWrap>But that was years ago."
GARBAGE = "<WordWrap>\\da[10]"


def _adapter() -> tuple[LunaAdapter, list[Dialogue]]:
    seen: list[Dialogue] = []
    return LunaAdapter(on_dialogue=seen.append), seen


def test_state_starts_idle():
    adapter, _ = _adapter()

    state = adapter.state()

    assert state["running"] is False
    assert state["connected"] is False
    assert state["received"] == 0
    assert state["dropped"] == 0
    assert state["last_line"] is None
    assert state["names"] == []


def test_accepted_frame_updates_line_and_names():
    adapter, seen = _adapter()

    adapter._handle_frame(TAGGED)

    assert len(seen) == 1
    state = adapter.state()
    assert state["received"] == 1
    assert state["dropped"] == 0
    assert state["last_line"] is not None
    line = state["last_line"]
    assert isinstance(line, dict)
    assert line["speaker"] == "Man"
    assert line["text"] == "Tch! If I ever see you again..."
    assert state["names"] == [{"name": "Man", "count": 1, "last_seen": line["at"]}]


def test_repeated_frame_counts_as_received_but_not_spoken_twice():
    adapter, seen = _adapter()

    adapter._handle_frame(TAGGED)
    adapter._handle_frame(TAGGED)

    assert len(seen) == 1
    state = adapter.state()
    assert state["received"] == 2
    assert state["names"] == [{"name": "Man", "count": 1, "last_seen": state["last_line"]["at"]}]


def test_filtered_frame_is_counted_with_its_reason():
    adapter, seen = _adapter()
    reasons: list[str] = []
    adapter._on_filtered = lambda reason, raw: reasons.append(reason)

    adapter._handle_frame(GARBAGE)

    assert seen == []
    assert reasons == ["garbage"]
    state = adapter.state()
    assert state["dropped"] == 1
    assert state["last_filtered"] == "garbage"
    assert state["last_raw"] == GARBAGE


def test_narrator_line_has_no_seen_name():
    adapter, seen = _adapter()

    adapter._handle_frame(NAMELESS)

    assert len(seen) == 1
    assert seen[0].speaker is None
    assert adapter.state()["names"] == []


def test_byte_frames_are_decoded():
    adapter, seen = _adapter()

    adapter._handle_frame(TAGGED.encode("utf-8"))

    assert len(seen) == 1


def test_reset_stats_clears_counters_and_names():
    adapter, _ = _adapter()
    adapter._handle_frame(TAGGED)

    adapter.reset_stats()

    state = adapter.state()
    assert state["received"] == 0
    assert state["names"] == []
    assert state["last_line"] is None


class _Registry:
    def names(self) -> list[str]:
        return ["Man"]


def test_hook_names_flags_registered_speakers():
    adapter, _ = _adapter()
    adapter._handle_frame(TAGGED)
    app = NovaApp.__new__(NovaApp)
    app.luna = adapter
    app.registry = _Registry()  # type: ignore[assignment]

    names = app.hook_names()

    assert len(names) == 1
    assert names[0]["name"] == "Man"
    assert names[0]["registered"] is True
    assert names[0]["count"] == 1
