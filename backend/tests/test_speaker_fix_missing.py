"""HTTP surface for the manual missing-voice fix (POST /speakers/fix-missing).

Uses a stub runtime so no listener, engine or model is started.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from novatts import main as main_mod
from novatts.main import NovaApp, app
from novatts.registry.speakers import SpeakerRegistry
from novatts.tts.voice_manager import VoiceManager


class FakeBackend:
    """Deterministic voice list; emptied to simulate an offline engine."""

    def __init__(self, voices: list[str]):
        self.voices = voices

    def list_voices(self) -> list[str]:
        return list(self.voices)


@pytest.fixture()
def ctx(tmp_path):
    backend = FakeBackend(["f-female-0001", "f-female-0002", "m-male-0001"])
    registry = SpeakerRegistry(tmp_path / "speakers.json")
    registry.register("Athena")
    registry.update("Athena", voice="gone-voice")
    registry.register("Rick")
    registry.update("Rick", voice="f-female-0001")
    voices = VoiceManager(
        backend, registry, cache_dir=tmp_path / "cache", cache_enabled=False
    )
    runtime = NovaApp.__new__(NovaApp)
    runtime.registry = registry  # type: ignore[assignment]
    runtime.voices = voices  # type: ignore[assignment]
    return backend, registry, runtime


@pytest.fixture()
def client(ctx, monkeypatch) -> TestClient:
    _, _, runtime = ctx
    monkeypatch.setattr(main_mod, "_runtime", runtime)
    return TestClient(app)


def test_fix_all_missing(client, ctx):
    backend, registry, _ = ctx
    data = client.post("/speakers/fix-missing", json={"speaker": ""}).json()
    assert len(data["fixed"]) == 1
    fix = data["fixed"][0]
    assert fix["speaker"] == "Athena"
    assert fix["from"] == "gone-voice"
    assert fix["to"] in {"f-female-0001", "f-female-0002", "m-male-0001"}
    # Rick's voice was available and must stay untouched.
    assert registry.get("Rick").voice == "f-female-0001"
    # The fix is persisted: a reload from disk shows the new mapping.
    reloaded = SpeakerRegistry(registry.file_path)
    assert reloaded.get("Athena").voice == fix["to"]
    # Nothing left to fix on a second run.
    assert client.post("/speakers/fix-missing", json={"speaker": ""}).json()["fixed"] == []


def test_fix_single_speaker(client, ctx):
    _, _, _ = ctx
    data = client.post("/speakers/fix-missing", json={"speaker": "Athena"}).json()
    assert len(data["fixed"]) == 1
    assert data["fixed"][0]["speaker"] == "Athena"


def test_fix_speaker_without_missing_voice(client, ctx):
    _, _, _ = ctx
    resp = client.post("/speakers/fix-missing", json={"speaker": "Rick"})
    assert resp.status_code == 400
    assert "no missing voice" in resp.json()["detail"]


def test_fix_unknown_speaker(client, ctx):
    _, _, _ = ctx
    resp = client.post("/speakers/fix-missing", json={"speaker": "Nobody"})
    assert resp.status_code == 404
    assert "Unknown speaker" in resp.json()["detail"]


def test_engine_offline_refuses(client, ctx):
    backend, _, _ = ctx
    backend.voices = []
    resp = client.post("/speakers/fix-missing", json={"speaker": ""})
    assert resp.status_code == 503
    assert "no voices" in resp.json()["detail"]