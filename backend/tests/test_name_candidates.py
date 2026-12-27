"""Name-candidate proposals: the "Name: ..." prefixes the strict parsers
refused. They are cut off at the colon and surfaced on the Characters screen
as one-click linkable suggestions — never auto-registered.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novatts import main as main_mod
from novatts.main import NovaApp, app
from novatts.parser import name_candidate
from novatts.registry.candidates import NameCandidateStore


# --- pure parser helper ---------------------------------------------------


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('Naam: "Hoi"', "Naam"),
        ("rick: hallo", "rick"),
        ("Passenger 1: stop", "Passenger 1"),
        ("Mr. Smith: good morning", "Mr. Smith"),
        ("Hello: world", None),          # sentence starter
        ("Save game: 3", None),          # UI label
        ("I said: no", None),            # narration starter
        ("Chapter 1: dawn", None),       # UI label
        ("Pure narration here", None),   # no colon at all
        ("Otsu WAIT!", None),            # space form, not a colon prefix
        ("Zenda:", None),                # nothing after the colon
    ],
)
def test_name_candidate(text: str, want: str | None) -> None:
    assert name_candidate(text) == want


# --- runtime proposals -----------------------------------------------------


class _Registry:
    def names(self) -> list[str]:
        return ["Narrator", "Zenda"]


class _Blacklist:
    def filter_text(self, text: str, preserve_prefix: bool = False) -> str:
        return text


def _stub_runtime(tmp_path: Path) -> NovaApp:
    runtime = NovaApp.__new__(NovaApp)
    runtime.registry = _Registry()  # type: ignore[assignment]
    runtime.blacklist = _Blacklist()  # type: ignore[assignment]
    runtime.candidates = NameCandidateStore(tmp_path / "name_candidates.json", main_mod._MAX_NAME_CANDIDATES)
    return runtime


def test_candidates_accumulate_and_filter(tmp_path: Path) -> None:
    runtime = _stub_runtime(tmp_path)
    runtime._note_name_candidate('rick: hallo')
    runtime._note_name_candidate('rick: hallo opnieuw')
    runtime._note_name_candidate('Passenger 1: stop')
    # Registered names never become proposals.
    runtime._note_name_candidate('Zenda: hi')
    # Blacklisted names never become proposals (nothing blacklisted here,
    # but the guard must not blow up).
    runtime._note_name_candidate('Pure narration')

    out = runtime.speaker_candidates()
    names = [item["name"] for item in out]
    assert names == ["rick", "Passenger 1"]  # most-seen first
    assert out[0]["count"] == 2

    # Once linked (registered), the proposal disappears from the list.
    runtime.registry.names = lambda: ["Narrator", "Zenda", "rick"]  # type: ignore
    assert [item["name"] for item in runtime.speaker_candidates()] == ["Passenger 1"]


def test_candidates_endpoint(monkeypatch, tmp_path: Path) -> None:
    runtime = _stub_runtime(tmp_path)
    runtime._note_name_candidate('rick: hallo')
    monkeypatch.setattr(main_mod, "_runtime", runtime)
    # No context manager on purpose: entering it would run the app lifespan
    # and start the real runtime (adapters, player, TTS backend).
    client = TestClient(app)
    data = client.get("/speakers/candidates").json()
    assert data == {"candidates": [{"name": "rick", "count": 1}]}


def test_candidates_cap(tmp_path: Path) -> None:
    runtime = _stub_runtime(tmp_path)
    for i in range(main_mod._MAX_NAME_CANDIDATES + 5):
        runtime._note_name_candidate(f"Char{i}: hello")
    out = runtime.speaker_candidates()
    assert len(out) <= main_mod._MAX_NAME_CANDIDATES


def test_candidates_survive_restart(tmp_path: Path) -> None:
    """Proposals persist to disk and come back after a restart."""
    path = tmp_path / "name_candidates.json"
    runtime = _stub_runtime(path.parent)
    runtime.candidates.file_path = path
    runtime._note_name_candidate('rick: hallo')
    runtime._note_name_candidate('rick: hallo opnieuw')
    runtime.candidates.save()

    # A fresh store on the same file (what a restart constructs).
    reloaded = NameCandidateStore(path, main_mod._MAX_NAME_CANDIDATES)
    assert reloaded.items() == [{"name": "rick", "count": 2}]

    # The runtime keeps working off the reloaded store.
    runtime.candidates = reloaded
    out = runtime.speaker_candidates()
    assert out == [{"name": "rick", "count": 2}]