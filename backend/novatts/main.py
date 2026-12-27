"""NovaTTS FastAPI application."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import luna_games, luna_probe
from .adapters import ClipboardAdapter, LunaAdapter
from .auto_forward import HOTKEY_OPTIONS, AutoForward
from .blacklist import Blacklist, is_renpy_exception
from .config import BACKEND_DIR, Settings, settings
from .cutter_api import router as cutter_router
from .emotions import EmotionSounds
from .games import GameManager
from .models import Dialogue, Event, SpeakRequest
from .parser import name_candidate
from .player.audio import AudioPlayer, StreamUnavailable
from .qwen_manager import QwenManager
from .registry.candidates import NameCandidateStore
from .registry.speakers import SpeakerRegistry
from .tts.qwen import Qwen3Backend
from .tts.voice_manager import VoiceManager

log = logging.getLogger(__name__)

# How many detected windows the Game attach card receives per group. The GUI
# shows the matched ones first; this is only a payload cap.
_MAX_HINT_WINDOWS = 4

# Cap for unlinked speaker-name proposals on the Characters screen: enough
# for a game's cast, small enough that junk prefixes cannot pile up forever.
_MAX_NAME_CANDIDATES = 40


# ----------------------------------------------------------------------
# API schema
# ----------------------------------------------------------------------


class SpeakBody(BaseModel):
    text: str = Field(..., min_length=1)
    speaker: str | None = None
    instruct: str = ""
    emotion: str = "neutral"
    voice: str | None = None
    """Explicit voice override (bypasses registry)."""


class SpeakerPatchBody(BaseModel):
    voice: str | None = None


class SpeakerCreateBody(BaseModel):
    name: str = Field(..., min_length=1)


class SpeakerRenameBody(BaseModel):
    new_name: str = Field(..., min_length=1)


class SpeakerAliasBody(BaseModel):
    alias: str = Field(..., min_length=1)


class SpeakerFixBody(BaseModel):
    """Optional target for the manual missing-voice fix; empty = all."""

    speaker: str = ""


class GameBody(BaseModel):
    name: str = Field(..., min_length=1)


class BlacklistBody(BaseModel):
    custom_words: list[str] | None = None
    enabled_presets: list[str] | None = None


class EmotionAliasBody(BaseModel):
    expr: str = Field(..., min_length=1)
    tag: str = Field(..., min_length=1)


class VoiceCloneBody(BaseModel):
    name: str = Field(..., min_length=1)
    wav_b64: str = Field(...)
    """Base64-encoded WAV sample of the voice to clone."""
    ref_text: str = ""


class SettingsBody(BaseModel):
    qwen_bin: str | None = None
    qwen_model: str | None = None
    qwen_codec: str | None = None
    qwen_url: str | None = None
    qwen_default_voice: str | None = None
    qwen_samples_dir: str | None = None
    qwen_samples_dirs_extra: str | None = None
    qwen_codec_bin: str | None = None
    qwen_voicedesign_model: str | None = None
    qwen_tts_bin: str | None = None
    voice_design_dir: str | None = None
    voice_design_enabled: bool | None = None
    emotion_sounds_dir: str | None = None
    qwen_timeout: float | None = None
    qwen_extra_args: str | None = None
    qwen_autostart: bool | None = None
    qwen_auto_import_samples: bool | None = None
    poll_interval: float | None = None
    hook_mode: str | None = None
    luna_ws_url: str | None = None
    luna_exe: str | None = None
    hook_dedup_window: float | None = None
    actor_names: str | None = None
    auto_forward_enabled: bool | None = None
    auto_forward_target: str | None = None
    auto_forward_delay: float | None = None
    auto_forward_hotkey: str | None = None
    auto_forward_capture_hotkey: str | None = None
    strip_renpy_accessibility: bool | None = None


class StartLunaGameBody(BaseModel):
    """A game id from LunaTranslator's own game manager."""

    uid: str = Field(..., min_length=1)


class OpenAISpeechBody(BaseModel):
    """OpenAI-compatible /v1/audio/speech request."""

    model: str = Field(..., min_length=1)
    """Model identifier (nova-fast, nova-balanced, nova-expressive)."""
    input: str = Field(..., min_length=1, max_length=4096)
    """Text to synthesize."""
    voice: str = Field(..., min_length=1)
    """Voice name."""
    response_format: str = "mp3"
    """Output format: mp3, opus, aac, flac, wav, pcm."""
    speed: float = 1.0
    """Playback speed (0.25–4.0)."""
    instructions: str = ""
    """Voice design instructions."""


class VoiceDesignBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    """Te spreken zin (gaat via stdin naar qwen-tts)."""
    instruct: str = Field(..., min_length=1, max_length=1000)
    """Stem-beschrijving, bv. 'young female, cheerful, high pitch'."""
    language: str = "auto"
    seed: int = -1
    temperature: float = 0.9
    top_k: int = 50
    top_p: float = 1.0
    save_name: str = ""


class VoiceDesignPromoteBody(BaseModel):
    file: str = Field(..., min_length=1)
    voice_name: str = Field(..., min_length=1, max_length=80)


# ----------------------------------------------------------------------
# Application runtime
# ----------------------------------------------------------------------


class NovaApp:
    def __init__(self) -> None:
        self.games = GameManager()
        self.registry = SpeakerRegistry(self.games.speakers_path())
        # "Name: ..." prefixes the strict parsers refused: persisted as
        # proposals for the Characters screen (never auto-registered), so
        # they survive a restart. Lives beside the game's speakers.json.
        self.candidates = NameCandidateStore(
            self.games.name_candidates_path(), _MAX_NAME_CANDIDATES
        )
        self.qwen = Qwen3Backend()
        self.qwen_mgr = QwenManager()
        self.voices = VoiceManager(
            self.qwen, self.registry, settings.cache_dir, settings.cache_enabled
        )
        self.player = AudioPlayer()
        self.emotions = EmotionSounds(player=self.player, speak_words=settings.emotion_speak_words)
        self.blacklist = Blacklist()
        self.auto_forward = AutoForward(
            hotkey=settings.auto_forward_hotkey,
            capture_hotkey=settings.auto_forward_capture_hotkey,
            delay=settings.auto_forward_delay,
            target=settings.auto_forward_target,
            on_capture=self._on_auto_forward_capture,
        )
        # With the cache off, every line is a throwaway file that outlives its
        # own playback by exactly nothing: drop it here, once the player is
        # done. release() ignores emotion sounds and cached takes. The same
        # callback doubles as the line-end signal for auto-forward: the last
        # file of a line finishing means the line itself is over.
        self._line_end: tuple[int, Path] | None = None
        self._line_end_lock = threading.Lock()
        self.player.on_finished = self._on_playback_finished
        self.clipboard: ClipboardAdapter | None = None
        self.luna: LunaAdapter | None = None
        self._event_history: list[Event] = []

        # In "both" mode Luna and the clipboard can deliver the same line.
        # Remember the last accepted one (key, source, monotonic time).
        self._dedup_lock = threading.Lock()
        self._last_dialogue: tuple[tuple[str, str], str, float] | None = None

        self._pending_lock = threading.Lock()
        self._pending_dialogue: Dialogue | None = None
        self._pending_seq = 0
        self._worker_seq = 0
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None
        self._running = False

    # -- lifecycle -----------------------------------------------------

    def start(self) -> None:
        try:
            self.qwen_mgr.maybe_autostart()
        except Exception as exc:
            log.warning("Qwen autostart failed (non-fatal): %s", exc)
        self.player.start()
        self.auto_forward.target = self.effective_auto_forward_target()
        self.auto_forward.start()
        self.auto_forward.set_enabled(settings.auto_forward_enabled)

        self._running = True
        self._worker = threading.Thread(target=self._dialogue_worker, name="dialogue-worker", daemon=True)
        self._worker.start()
        self._sync_adapters()
        log.info(
            "NovaTTS started (qwen_online=%s, hook_mode=%s)",
            self.qwen.is_available(),
            self._hook_mode(),
        )

    def stop(self) -> None:
        if self.clipboard:
            self.clipboard.stop()
        if self.luna:
            self.luna.stop()
        self._running = False
        with suppress(Exception):
            self._wake.set()
        if self._worker:
            with suppress(Exception):
                self._worker.join(timeout=2.0)
            self._worker = None
        self.auto_forward.stop()
        self.player.stop()
        import contextlib

        with contextlib.suppress(Exception):
            self.qwen_mgr.stop()
        with contextlib.suppress(Exception):
            # Ephemeral audio cache: discard on clean shutdown so it can't
            # grow unboundedly across sessions.
            self.voices.clear_cache()
        with contextlib.suppress(Exception):
            # Ephemeral raw clipboard log: same policy — nothing persists.
            if self.clipboard:
                self.clipboard.raw_log.clear()
        self.registry.maybe_autosave()
        # Name proposals persist across restarts (unlike the caches above).
        self.candidates.save()

    # -- input adapters -------------------------------------------------

    def _hook_mode(self) -> str:
        mode = (settings.hook_mode or "").strip().lower()
        return mode if mode in {"clipboard", "luna", "both"} else "both"

    def _sync_adapters(self) -> None:
        """Create/start/stop adapters to match ``hook_mode``.

        Runs after start and whenever settings change. Objects are kept
        around when idle so ``/status`` and the raw clipboard log still
        work, but only the adapters the mode asks for actually listen.
        """
        mode = self._hook_mode()
        if self.clipboard is None:
            self.clipboard = ClipboardAdapter(
                on_dialogue=self.on_dialogue,
                blacklist=self.blacklist,
                on_filtered=self._on_adapter_filtered,
            )
            self.clipboard.set_known_speakers(self.registry.names())
        if self.luna is None:
            self.luna = LunaAdapter(
                on_dialogue=self.on_dialogue,
                on_filtered=self._on_adapter_filtered,
            )
            self.luna.set_known_speakers(self.registry.names())
        else:
            # A changed URL needs a reconnect: stop before swapping it.
            wanted_url = (settings.luna_ws_url or "").strip()
            if self.luna.url != wanted_url:
                if self.luna.is_running():
                    self.luna.stop()
                self.luna.set_url(wanted_url)

        # The placeholder mapping is read at parse time on every line, so a
        # settings change takes effect without a reconnect.
        self.clipboard.set_name_codes(settings.actor_names)
        self.luna.set_name_codes(settings.actor_names)

        want_clipboard = mode in {"clipboard", "both"}
        want_luna = mode in {"luna", "both"}
        if want_clipboard and not self.clipboard.is_running():
            self.clipboard.start()
        elif not want_clipboard and self.clipboard.is_running():
            self.clipboard.stop()
        if want_luna and not self.luna.is_running():
            self.luna.start()
        elif not want_luna and self.luna.is_running():
            self.luna.stop()

    def _is_duplicate_dialogue(self, dialogue: Dialogue) -> bool:
        """True when this exact line was just accepted recently.

        Some games / hook routes emit the same line more than once. Suppress an
        identical line (same speaker + text, after whitespace normalization)
        that arrives within ``hook_dedup_window`` seconds, regardless of which
        adapter delivered it. Set the window to 0 to disable.
        """
        key = ((dialogue.speaker or ""), " ".join(dialogue.text.split()).casefold())
        now = time.monotonic()
        window = max(0.0, settings.hook_dedup_window)
        if window <= 0:
            return False
        with self._dedup_lock:
            previous = self._last_dialogue
            duplicate = (
                previous is not None
                and previous[0] == key
                and (now - previous[2]) <= window
            )
            # Only a fresh line becomes the reference: recording the copy we
            # just dropped would make a real repeat look like a duplicate again.
            if not duplicate:
                self._last_dialogue = (key, dialogue.source, now)
        return duplicate

    # -- Luna diagnostics ------------------------------------------------

    def hook_names(self) -> list[dict[str, object]]:
        """Speaker names the hook delivered, flagged registered or not."""
        registered = {name.casefold() for name in self.registry.names()}
        seen = self.luna.names_seen() if self.luna else []
        return [
            {**item, "registered": str(item["name"]).casefold() in registered}
            for item in seen
        ]

    def luna_status(self) -> dict[str, Any]:
        """Everything the GUI's Luna card shows, including process detection."""
        mode = self._hook_mode()
        if self.luna is not None:
            state = self.luna.state()
        else:
            state = {
                "running": False,
                "connected": False,
                "url": settings.luna_ws_url,
                "clients": 0,
                "received": 0,
                "dropped": 0,
                "last_raw": "",
                "last_line": None,
                "last_filtered": "",
                "last_error": "",
                "names": [],
            }
        probe = luna_probe.probe_luna(settings.luna_ws_url)
        exe = (settings.luna_exe or "").strip()
        exe_exists = bool(exe) and Path(exe).expanduser().is_file()
        hint = luna_probe.describe_state(
            mode=mode,
            adapter_running=bool(state["running"]),
            connected=bool(state["connected"]),
            server_up=bool(probe["server_up"]),
            process_running=bool(probe["process_running"]),
            host=str(probe["host"]),
            port=int(probe["port"]),
        )
        return {
            "available": True,
            "mode": mode,
            "url": state["url"],
            "host": probe["host"],
            "port": probe["port"],
            "adapter_running": state["running"],
            "connected": state["connected"],
            "clients": state["clients"],
            "received": state["received"],
            "dropped": state["dropped"],
            "last_raw": state["last_raw"],
            "last_line": state["last_line"],
            "last_filtered": state["last_filtered"],
            "last_error": state["last_error"],
            "server_up": probe["server_up"],
            "process_running": probe["process_running"],
            "processes": probe["processes"],
            "luna_exe": exe,
            "luna_exe_exists": exe_exists,
            "can_launch": exe_exists and not probe["process_running"],
            "hint": hint,
            "names": self.hook_names(),
        }

    def reconnect_luna(self) -> dict[str, Any]:
        """Force a websocket reconnect (Luna restarted, or the URL changed)."""
        if self.luna is not None and self.luna.is_running():
            self.luna.stop()
        self._sync_adapters()
        return self.luna_status()

    def launch_luna(self) -> dict[str, Any]:
        """Start the user's LunaTranslator executable as an external process.

        NovaTTS never ships or embeds Luna (GPL-3.0): this only runs a path
        the user configured in Settings, and only when Luna is not already
        running.
        """
        probe = luna_probe.probe_luna(settings.luna_ws_url)
        if probe["process_running"]:
            return {
                **self.luna_status(),
                "status": "already_running",
                "message": "Luna is already running: " + ", ".join(probe["processes"]),
            }
        exe = Path(settings.luna_exe).expanduser() if (settings.luna_exe or "").strip() else None
        if exe is None or not exe.is_file():
            raise HTTPException(
                status_code=400,
                detail=(
                    "No LunaTranslator executable configured. Set it in Settings, "
                    "or start LunaTranslator yourself."
                ),
            )
        try:
            subprocess.Popen(
                [str(exe)],
                cwd=str(exe.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not start Luna: {exc}") from exc
        return {
            **self.luna_status(),
            "status": "launched",
            "message": "LunaTranslator started — attach the game process inside Luna.",
        }

    # -- Luna level 2: game discovery / start-with-game -------------------

    def luna_games(self) -> dict[str, Any]:
        """Running game windows plus the games Luna itself knows about.

        Luna's game list is read from its ``userconfig`` folder; nothing is
        written and no game process is touched.
        """
        probe = luna_probe.probe_luna(settings.luna_ws_url)
        exe = (settings.luna_exe or "").strip()
        exe_path = Path(exe).expanduser() if exe else None
        exe_exists = bool(exe_path and exe_path.is_file())
        store = luna_games.read_game_store(exe)
        known: list[luna_games.LunaGame] = store["games"]

        windows = luna_games.list_game_windows()
        running: set[str] = set()
        matched: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []
        for window in windows:
            path = luna_games.normalize_path(str(window.get("exe", "")))
            if path:
                running.add(path)
            match = luna_games.match_game(known, str(window.get("exe", "")))
            window["uid"] = match.uid if match else None
            window["luna_title"] = match.title if match else ""
            window["known"] = match is not None
            (matched if match else unmatched).append(window)

        games = [
            {
                "uid": game.uid,
                "title": game.title,
                "path": game.path,
                "running": luna_games.normalize_path(game.path) in running,
            }
            for game in known
        ]

        luna_running = bool(probe["process_running"])
        can_launch = exe_exists and not luna_running
        if not exe_exists:
            hint = (
                "Set the LunaTranslator executable in Settings to start Luna or "
                "a game from here."
            )
        elif luna_running:
            hint = (
                "Luna is running — use Show Luna and attach the game inside "
                "Luna's own window; Luna has no external attach command."
            )
        elif games:
            hint = (
                "Pick a game to start LunaTranslator and the game in one step, "
                "or start Luna alone."
            )
        else:
            hint = (
                "Luna's game list was not found next to the executable. Add the "
                "game in Luna's game manager once, or start Luna alone."
            )

        return {
            "available": True,
            "luna_exe": exe,
            "luna_exe_exists": exe_exists,
            "luna_running": luna_running,
            "processes": probe["processes"],
            "config_dir": store["config_dir"],
            "store_file": store["file"],
            "store_error": store["error"],
            "can_launch": can_launch,
            "can_start_game": can_launch and bool(games),
            "games": games,
            "windows": matched[:_MAX_HINT_WINDOWS],
            "other_windows": unmatched[:_MAX_HINT_WINDOWS],
            "hint": hint,
        }

    def start_luna_game(self, uid: str) -> dict[str, Any]:
        """Launch LunaTranslator *and* one of its games via ``--Exec <uid>``.

        ``--Exec`` is Luna's own entry point: Luna starts the game from its
        game manager and hooks it. NovaTTS only passes the id, so the game is
        still launched and hooked by Luna (GPL-3.0), not by NovaTTS.
        """
        store = luna_games.read_game_store(settings.luna_exe)
        game = next((g for g in store["games"] if g.uid == uid), None)
        if game is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Unknown Luna game id. Refresh the game list, or add the game "
                    "in LunaTranslator's game manager."
                ),
            )

        probe = luna_probe.probe_luna(settings.luna_ws_url)
        if probe["process_running"]:
            return {
                **self.luna_games(),
                "status": "already_running",
                "message": (
                    "Luna is already running. Starting it again would launch the "
                    "game twice — use Show Luna and attach the game there."
                ),
            }

        wanted = luna_games.normalize_path(game.path)
        for window in luna_games.list_game_windows():
            if luna_games.normalize_path(str(window.get("exe", ""))) == wanted:
                return {
                    **self.luna_games(),
                    "status": "game_running",
                    "message": (
                        f"{game.title} is already running. Open Luna and attach it "
                        "there; Luna cannot attach to a running game from outside."
                    ),
                }

        exe = Path(settings.luna_exe).expanduser() if (settings.luna_exe or "").strip() else None
        if exe is None or not exe.is_file():
            raise HTTPException(
                status_code=400,
                detail=(
                    "No LunaTranslator executable configured. Set it in Settings, "
                    "or start LunaTranslator yourself."
                ),
            )
        try:
            subprocess.Popen(
                [str(exe), "--Exec", game.uid],
                cwd=str(exe.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not start Luna: {exc}") from exc

        return {
            **self.luna_games(),
            "status": "launched",
            "message": (
                f"LunaTranslator started with {game.title}. Luna launches and "
                "hooks the game; keep Hook mode on 'both' or 'luna'."
            ),
        }

    def focus_luna(self) -> dict[str, Any]:
        """Bring an already running LunaTranslator window to the front."""
        probe = luna_probe.probe_luna(settings.luna_ws_url)
        if not probe["process_running"]:
            return {
                **self.luna_status(),
                "status": "not_running",
                "message": "LunaTranslator is not running — start it first.",
            }
        result = luna_games.focus_luna_window()
        if result["raised"]:
            status = "focused"
            message = "Luna is in the foreground — attach the game inside Luna."
        elif result["found"]:
            status = "found"
            message = (
                "Luna's window exists but Windows refused to raise it. Click it "
                "on the taskbar, then attach the game."
            )
        else:
            status = "no_window"
            message = (
                "No Luna window found (it may be hidden in the tray). Open Luna "
                "from the tray icon, then attach the game."
            )
        return {**self.luna_status(), "status": status, "message": message}

    def _on_auto_forward_capture(self, _title: str) -> None:
        """Persist a target captured with the global capture hotkey."""
        self.store_auto_forward_target()

    def effective_auto_forward_target(self) -> str:
        """Target for the active game, falling back to the global setting.

        A game's captured window wins over ``auto_forward_target`` from
        ``.env`` so switching games restores the right window, while the
        global value still serves as the default for games without one.
        """
        if self.games.active():
            saved = self.games.auto_forward_window()
            if saved:
                return saved.strip().lower()
        return (settings.auto_forward_target or "").strip().lower()

    def store_auto_forward_target(self) -> None:
        """Persist the current target: with the active game, else globally.

        Linked games keep it beside their speakers.json inside the game
        folder, so the capture survives restarts and game switches.
        """
        if self.games.active():
            path = self.games.set_auto_forward_window(self.auto_forward.target)
            if path is not None:
                log.info("auto-forward: target saved with game %r (%s)", self.games.active(), path)
                return
        _persist_settings({"auto_forward_target": self.auto_forward.target})

    def _on_playback_finished(self, path: Path) -> None:
        """Player callback: release the clip and detect "line finished".

        Every file (emotion sound or TTS chunk) fires this. The last file of
        a line is registered in ``_line_end`` before playback starts, so this
        is the one signal that the whole line is over. A newer clipboard line
        bumps the sequence and interrupts playback, which makes the stale
        check suppress the keystroke instead of advancing the game mid-line.
        """
        self.voices.release(path)
        with self._line_end_lock:
            end = self._line_end
            if end is None or end[1] != path:
                return
            self._line_end = None
            seq = end[0]
        if not self._is_stale(seq):
            self.auto_forward.notify_spoken()

    def _synth_emotion_aware(self, dialogue: Dialogue) -> list[Path]:
        cleaned, emotions = self.emotions.extract(dialogue.text)
        paths: list[Path] = []
        pending_text: str | None = None
        for kind, value in self.emotions.plan(cleaned, emotions):
            if kind == "sound":
                ep = self.emotions.resolve_path(value)
                if ep is not None:
                    paths.append(ep)
                continue
            pending_text = value
            try:
                paths.append(self.voices.synthesize(Dialogue(speaker=dialogue.speaker, text=value, source=dialogue.source, instruct=dialogue.instruct)))
            except Exception as exc:
                log.error("Synthesis failed: %s", exc)
                self._emit(Event("error", {"source": "clipboard", "error": str(exc)}))
        if not paths and pending_text:
            # One retry of the same chunk. Never fall back to `dialogue` itself:
            # that is the raw line, emotion words included, so it would put back
            # exactly the words that were just stripped.
            try:
                paths.append(self.voices.synthesize(Dialogue(speaker=dialogue.speaker, text=pending_text, source=dialogue.source, instruct=dialogue.instruct)))
            except Exception as exc:
                log.error("Synthesis failed on retry: %s", exc)
                self._emit(Event("error", {"source": "clipboard", "error": str(exc)}))
        return paths

    def _dialogue_worker(self) -> None:
        import time

        while self._running:
            self._wake.wait(timeout=0.5)
            if not self._running:
                return
            if self._pending_dialogue is None:
                self._wake.clear()
                continue
            self._wake.clear()
            time.sleep(0.12)
            with self._pending_lock:
                dialogue = self._pending_dialogue
                seq = self._pending_seq
                self._pending_dialogue = None
            if dialogue is None:
                continue
            with self._pending_lock:
                latest = self._pending_seq
            if seq != latest:
                log.info("Skipped stale dialogue seq=%d latest=%d", seq, latest)
                self._emit(Event("skipped", {"speaker": dialogue.speaker, "text": dialogue.text[:60]}))
                continue
            if settings.streaming_enabled:
                try:
                    self._play_streaming(dialogue, seq)
                    continue
                except StreamUnavailable as exc:
                    log.warning("Live stream unavailable (%s); file fallback", exc)
                except Exception as exc:
                    log.error("Streaming failed: %s", exc)
                    self._emit(Event("error", {"source": "clipboard", "error": str(exc)}))
                    continue
            voice = self.voices.resolve_voice(dialogue.speaker) if dialogue.speaker else ""
            try:
                paths = self._synth_emotion_aware(dialogue)
                if not paths:
                    # Nothing playable (a stage direction stripped to empty,
                    # every clip missing, synthesis down): there is no
                    # playback to finish, so advance after the silent pause.
                    self._notify_silent_line(seq)
                    continue
            except Exception as exc:
                log.error("Synthesis failed: %s", exc)
                self._emit(Event("error", {"source": "clipboard", "error": str(exc)}))
                continue
            with self._pending_lock:
                latest2 = self._pending_seq
            if seq != latest2:
                log.info("Skipped stale after synth seq=%d latest=%d", seq, latest2)
                self._emit(Event("skipped", {"speaker": dialogue.speaker, "text": dialogue.text[:60]}))
                continue
            with self._line_end_lock:
                self._line_end = (seq, paths[-1])
            self.player.enqueue_interrupt(paths[0])
            for p in paths[1:]:
                self.player.enqueue(p)
            self._emit(Event("queued", {"speaker": dialogue.speaker, "voice": voice or "(default)", "files": len(paths)}))

    # -- dialogue pipeline ---------------------------------------------

    def _is_stale(self, seq: int) -> bool:
        with self._pending_lock:
            return seq != self._pending_seq

    def _notify_silent_line(self, seq: int) -> None:
        """Advance the game for a line that produced no audio at all.

        Auto-forward is driven by playback finishing: the last file of a line
        (or a drained stream) is what tells Ren'Py to take the next line. A
        line that strips to nothing -- a stage direction in asterisks
        ("*laughs*", "*she looks away*"), a bare "..." -- plays nothing, so
        no callback ever runs and the game sits waiting for a click. Treat
        such a line as finished once it is accepted, after the silent-line
        delay so the pause the line was written for still happens.
        """
        if self._is_stale(seq):
            return
        self.auto_forward.notify_silent()

    def _play_streaming(self, dialogue: Dialogue, seq: int) -> None:
        """Play a clipboard line straight from the pcm stream (no WAV file).

        Raises StreamUnavailable when no audio device is usable, so the
        caller can fall back to the file path before any GPU work starts.
        A line superseded mid-stream is cut off and reported as skipped,
        mirroring the file path's stale checks.
        """
        from .tts.pcm import file_to_pcm24

        cleaned, emotions = self.emotions.extract(dialogue.text)
        plan = self.emotions.plan(cleaned, emotions)
        if not plan:
            # A line that strips to nothing ("*laughs*", "...") never reaches
            # the stream, so nothing fires the auto-forward callback. Advance.
            self._notify_silent_line(seq)
            return
        session = self.player.begin_stream(
            prebuffer_sec=settings.stream_prebuffer_sec,
            gain=settings.stream_gain,
        )
        voice = self.voices.resolve_voice(dialogue.speaker) if dialogue.speaker else ""
        fed_any = False
        stopped = False
        try:
            for kind, value in plan:
                if stopped or self._is_stale(seq):
                    stopped = True
                    break
                if kind == "sound":
                    ep = self.emotions.resolve_path(value)
                    if ep is None:
                        continue
                    pcm = file_to_pcm24(ep)
                    if not pcm:
                        continue
                    if not self.player.feed_stream(session, pcm):
                        stopped = True
                        break
                    fed_any = True
                    continue
                gen = self.voices.stream_pcm(
                    Dialogue(
                        speaker=dialogue.speaker,
                        text=value,
                        source=dialogue.source,
                        instruct=dialogue.instruct,
                    ),
                    is_cancelled=lambda: self._is_stale(seq),
                )
                try:
                    for block in gen:
                        if self._is_stale(seq) or not self.player.feed_stream(session, block):
                            stopped = True
                            break
                        fed_any = True
                except Exception as exc:
                    # A truncated HTTP stream plays whatever arrived: the
                    # server documents mid-stream failure as truncation.
                    # Anything else before the first byte is a real failure.
                    if not fed_any:
                        raise
                    log.warning("Stream truncated, playing buffered audio: %s", exc)
                    break
                finally:
                    gen.close()
            if stopped or self._is_stale(seq):
                self.player.abort_stream(session)
                log.info("Skipped stale stream seq=%d", seq)
                self._emit(Event("skipped", {"speaker": dialogue.speaker, "text": dialogue.text[:60]}))
                return
            if not fed_any:
                # Nothing playable (same as the file path's empty plan).
                # No audio means no stream-drain callback, so advance here.
                self.player.abort_stream(session)
                self._notify_silent_line(seq)
                return
            self.player.finish_stream(session)
            self.auto_forward.notify_after_stream(session)
            self._emit(Event("queued", {"speaker": dialogue.speaker, "voice": voice or "(default)", "stream": True}))
        except BaseException:
            self.player.abort_stream(session)
            raise

    def _check_exception_filter(self, raw_text: str) -> bool:
        if is_renpy_exception(raw_text):
            log.debug("Skipping RenPy exception dump")
            self._emit(Event("filtered", {"reason": "renpy_exception", "text": raw_text[:120]}))
            return True
        return False

    def _on_adapter_filtered(self, reason: str, raw: str) -> None:
        """Report a capture the adapter dropped before parsing."""
        self._emit(Event("filtered", {"reason": reason, "text": raw[:120]}))

    def _register_seen_speaker(self, speaker: str | None) -> bool:
        if not speaker:
            return False
        try:
            if speaker in self.registry.names():
                return False
            self.registry.register(speaker)
            # New characters are most likely female (male samples carry an M-
            # prefix); pre-assign an unused female default so the line plays
            # with a fitting, unique voice immediately.
            try:
                from .tts.voice_manager import default_voice_for_new_speaker

                taken = {spk.voice for spk in self.registry.all() if spk.voice}
                suggestion = default_voice_for_new_speaker(self.voices.voice_options(), taken)
            except Exception:
                suggestion = ""
            if suggestion:
                self.registry.update(speaker, voice=suggestion)
            self.registry.save()
            self._emit(Event("speaker_discovered", {"speaker": speaker, "voice": suggestion or "(default)"}))
            return True
        except Exception:
            return False

    def _note_name_candidate(self, text: str) -> None:
        """Propose a refused ``Name: ...`` prefix as a character candidate.

        The strict parsers deliberately reject many prefixes so narration is
        never invented as a speaker ("not every character gets caught" is the
        point). Instead of dropping such a name silently, keep it here: the
        Characters screen shows it with a link button, and only an explicit
        click registers it. The name is cut off at the colon — the rest of
        the line never enters the proposal.
        """
        name = name_candidate(text or "")
        if not name:
            return
        if self._is_registered_speaker(name) or self._is_blacklisted_speaker(name):
            return
        self.candidates.note(name)

    def speaker_candidates(self) -> list[dict[str, Any]]:
        """Unlinked name proposals for the GUI, most-seen first."""
        registered = {name.casefold() for name in self.registry.names()}
        items = self.candidates.items()
        return sorted(
            (item for item in items if str(item["name"]).casefold() not in registered),
            key=lambda item: (-int(item["count"]), str(item["name"]).lower()),
        )

    def _is_blacklisted_speaker(self, name: str | None) -> bool:
        """True when the speaker name itself is blocked by the blacklist.

        Users block junk names (mod labels, HUD fragments) so the real speaker
        inside the line can be detected. A name counts as blocked when the
        blacklist strips it to nothing.
        """
        if not name:
            return False
        try:
            return not self.blacklist.filter_text(name, preserve_prefix=False).strip()
        except Exception:
            return False

    def _reparse_dialogue(self, text: str, source: str, instruct: str) -> Dialogue | None:
        parser = self.luna.parser if source == "luna" else (self.clipboard.parser if self.clipboard else None)
        if parser is None:
            return None
        try:
            result = parser.parse(text, source=source, instruct=instruct)
        except Exception:
            return None
        # The RenPy parser is strict (max 2 name words). When it can't find a
        # speaker but the text still looks like "Name: ...", fall back to the
        # more permissive Luna parser so mod-prefixed lines can be unwrapped.
        if result.speaker is None and source != "luna" and self.luna and self.luna.parser:
            try:
                alt = self.luna.parser.parse(text, source=source, instruct=instruct)
                if alt.speaker:
                    return alt
            except Exception:
                pass
        return result

    def _unwrap_blacklisted_speaker(self, dialogue: Dialogue) -> Dialogue:
        """Drop blacklisted speaker prefixes so the real speaker can surface.

        Some games/mods prefix a line with a label that looks like a speaker
        ("SanchoMod: Bonus scene mode: Zenda: Hi"). The parser picks the first
        name; if that name is blacklisted, re-parse the remainder until we
        reach a speaker that is not blocked (or run out of names). When the
        remainder parses into another unknown speaker but still contains a
        deeper registered speaker, keep unwrapping so the real character wins.
        """
        current = dialogue
        saw_blacklisted = False
        for _ in range(4):
            blacklisted = self._is_blacklisted_speaker(current.speaker)
            if blacklisted:
                saw_blacklisted = True
            elif not saw_blacklisted:
                # No blacklisted prefix seen. Still prefer a registered speaker
                # hidden behind an unknown/mod label chain (e.g. clipboard
                # blacklist removed the first label, leaving "Bonus scene mode:
                # Zenda: Hi" -> unknown speaker + nested real speaker).
                if current.speaker and not self._is_registered_speaker(current.speaker):
                    candidate = self._reparse_dialogue(current.text, current.source, current.instruct)
                    if candidate and candidate.speaker:
                        # Registered nested speaker wins.
                        if self._is_registered_speaker(candidate.speaker):
                            current = candidate
                            saw_blacklisted = True  # allow further unwrap
                            continue
                        # Speaker-only/name chain ("Bonus scene mode: Zenda:")
                        # where the inner value is itself a bare speaker name.
                        if self._looks_nested_speaker(current.text) and not candidate.text.strip():
                            current = candidate
                            saw_blacklisted = True
                            continue
                return current
            else:
                # We already stripped a blacklisted prefix. Prefer a registered
                # speaker; if this one is unknown but the text unwraps further,
                # keep looking for a registered name.
                if current.speaker and self._is_registered_speaker(current.speaker):
                    return current
                candidate = self._reparse_dialogue(current.text, current.source, current.instruct)
                if candidate is None or not candidate.speaker:
                    # Maybe the remainder is just "Name:" with no text.
                    tail = self._speaker_only(current.text, current.source, current.instruct)
                    return tail or current
                # Keep drilling: after a confirmed blacklisted prefix, nested
                # unknown labels are more likely junk than real speakers.
                if not self._is_registered_speaker(current.speaker) or self._is_registered_speaker(candidate.speaker):
                    current = candidate
                    continue
                return current

            # Current speaker is blacklisted: re-parse the remainder.
            candidate = self._reparse_dialogue(current.text, current.source, current.instruct)
            if candidate is None or not candidate.speaker:
                # No further speaker tag found; keep the text, drop the bad name.
                if candidate and candidate.text.strip():
                    tail = self._speaker_only(candidate.text, current.source, current.instruct)
                    return tail or candidate
                tail = self._speaker_only(current.text, current.source, current.instruct)
                if tail:
                    return tail
                text = candidate.text if (candidate and candidate.text.strip()) else current.text
                return Dialogue(speaker=None, text=text, source=current.source, instruct=current.instruct)
            current = candidate

        # Still unresolved after several unwraps.
        if self._is_blacklisted_speaker(current.speaker):
            return Dialogue(speaker=None, text=current.text, source=current.source, instruct=current.instruct)
        return current

    def _looks_nested_speaker(self, text: str) -> bool:
        """True when text is a simple nested speaker/name chain ("Zenda:")."""
        raw = (text or "").strip()
        if not raw.endswith(":"):
            return False
        # Only treat as a nested speaker chain when it looks like one label.
        name = raw[:-1].strip()
        return bool(name) and len(name) <= 40 and ":" not in name

    def _speaker_only(self, text: str, source: str, instruct: str) -> Dialogue | None:
        """Parse a bare 'Name:' remainder (no dialogue after the colon)."""
        raw = (text or "").strip()
        if not raw.endswith(":") or len(raw) < 2:
            return None
        name = raw[:-1].strip()
        if not name:
            return None
        # Reuse the normal parser by giving it a dummy line, then drop the text.
        probe = self._reparse_dialogue(f"{name}: _", source, instruct)
        if probe is None or not probe.speaker:
            # Accept a plain registered/clean name as last resort.
            if self._is_registered_speaker(name):
                return Dialogue(speaker=name, text="", source=source, instruct=instruct)
            return None
        return Dialogue(speaker=probe.speaker, text="", source=source, instruct=instruct)

    def _is_registered_speaker(self, name: str | None) -> bool:
        if not name:
            return False
        try:
            return name.casefold() in {n.casefold() for n in self.registry.names()}
        except Exception:
            return False

    def on_dialogue(self, dialogue: Dialogue) -> None:
        raw = dialogue.text
        if self._check_exception_filter(raw):
            return
        # A line the strict parsers left as narration may still hide a real
        # character behind its "Name:" prefix. Propose it on the Characters
        # screen (linkable with one click) instead of dropping it silently.
        if dialogue.speaker is None:
            self._note_name_candidate(dialogue.text)
        # Drop a speaker name the user blacklisted (e.g. a mod/UI label) so the
        # real speaker inside the remainder can be detected.
        dialogue = self._unwrap_blacklisted_speaker(dialogue)
        # Second pass for non-clipboard sources (the clipboard adapter has
        # already filtered the raw line pre-parse). The speaker is resolved
        # by now, so the "Name: " prefix stays protected.
        filtered = self.blacklist.filter_text(dialogue.text)
        if not filtered.strip():
            self._emit(Event("filtered", {"reason": "blacklist", "speaker": dialogue.speaker, "text": raw[:80]}))
            return
        if filtered != dialogue.text:
            dialogue = Dialogue(speaker=dialogue.speaker, text=filtered, source=dialogue.source, instruct=dialogue.instruct)
            # Filtering may expose a new blacklisted-speaker prefix.
            dialogue = self._unwrap_blacklisted_speaker(dialogue)
        if not dialogue.is_voiceable:
            # Speaker-only line (e.g. "Zenda:") — register the speaker but don't speak.
            if dialogue.speaker:
                self._register_seen_speaker(dialogue.speaker)
                self._emit(Event("dialogue", {"speaker": dialogue.speaker, "text": "", "new": False}))
            return
        if self._is_duplicate_dialogue(dialogue):
            log.debug("Ignoring duplicate %s line from %s", dialogue.source, dialogue.text[:60])
            self._emit(Event("deduped", {"source": dialogue.source, "text": dialogue.text[:80]}))
            return
        seen_new = self._register_seen_speaker(dialogue.speaker)
        voice = self.voices.resolve_voice(dialogue.speaker) if dialogue.speaker else ""
        if dialogue.speaker and not voice:
            self._emit(Event("unassigned_speaker", {"speaker": dialogue.speaker, "text": dialogue.text[:80]}))
        self._emit(Event("dialogue", {"speaker": dialogue.speaker, "text": dialogue.text[:120], "new": seen_new}))
        with self._pending_lock:
            self._pending_seq += 1
            self._pending_dialogue = dialogue
        with suppress(Exception):
            self.player.stop_current()
        self._wake.set()

    # -- API helpers ----------------------------------------------------

    def speak(self, req: SpeakRequest) -> dict[str, Any]:
        from .text_clean import clean_emotion_text, has_speakable_text

        # The user's aliases count here too, or a word they mapped by hand
        # would be spoken on this route while the clipboard route plays it.
        cleaned = clean_emotion_text(req.text, self.emotions.aliases, settings.emotion_speak_words)
        # "Aah!" cleans down to "!", which is not empty but also not speakable.
        if not has_speakable_text(cleaned):
            raise HTTPException(status_code=400, detail="Text empty after emotion filtering")
        dialogue = Dialogue(speaker=req.speaker, text=cleaned, source="api", instruct=req.instruct)
        voice = None if req.voice in (None, "", "default") else req.voice
        try:
            path = self.voices.synthesize(dialogue, voice_override=voice)
        except Exception as exc:
            self._emit(Event("error", {"source": "api", "error": str(exc)}))
            raise HTTPException(status_code=502, detail=f"TTS failed: {exc}") from exc
        self.player.enqueue_interrupt(path)
        self._emit(Event("queued", {"speaker": req.speaker, "file": path.name, "source": "api"}))
        return {"status": "queued", "file": path.name}

    def switch_game(self, name: str) -> dict[str, Any]:
        safe = self.games.set_active(name) if name.strip() else self.games.set_active("")
        new_path = self.games.speakers_path(safe)
        # Name proposals belong to the game's registry: persist the old ones
        # and load the new game's, same as the speaker registry itself.
        self.candidates.save()
        self.registry = SpeakerRegistry(new_path)
        self.candidates = NameCandidateStore(
            self.games.name_candidates_path(safe), _MAX_NAME_CANDIDATES
        )
        self.voices.registry = self.registry
        if self.clipboard:
            self.clipboard.set_known_speakers(self.registry.names())
        if self.luna:
            self.luna.set_known_speakers(self.registry.names())
            # Seen names and counters belong to the previous game's registry.
            self.luna.reset_stats()
        # Every game can remember its own game window; without a saved one the
        # global target stays in effect.
        self.auto_forward.target = self.effective_auto_forward_target()
        self._emit(Event("game_switched", {"game": safe, "speakers": len(self.registry.names())}))
        return {"game": safe, "speakers": self.registry.to_dict(), "path": str(new_path)}

    def fix_missing_voices(self, speaker: str = "") -> dict[str, Any]:
        """Manually reassign characters whose mapped voice is no longer on
        the engine (sample removed/deleted/never imported).

        Uses the same round-robin as the synthesis-time fallback, but
        *persists* the new mapping — so the Characters panel stops showing
        "missing" and the next line uses the fix without waiting for an
        automatic kick-in. With ``speaker`` set, only that character is
        reassigned. The engine must list voices; with an empty list there
        is nothing to rotate through.
        """
        voices = self.voices.voice_options()
        voice_set = set(voices)
        if not voices:
            raise HTTPException(
                status_code=503,
                detail="The engine lists no voices — start Qwen and try again.",
            )
        targets = [
            spk for spk in self.registry.all()
            if spk.voice and spk.voice not in voice_set
        ]
        if speaker.strip():
            targets = [spk for spk in targets if spk.name == speaker.strip()]
            if not targets:
                if speaker.strip() not in self.registry.names():
                    raise HTTPException(status_code=404, detail=f"Unknown speaker: {speaker!r}")
                raise HTTPException(status_code=400, detail=f"{speaker} has no missing voice to fix.")
        fixed: list[dict[str, str]] = []
        for spk in targets:
            old = spk.voice
            replacement = self.voices.next_fallback_voice(spk.name)
            if replacement and replacement != old:
                # update() mutates the same Speaker object `spk` points at,
                # so the old voice must be captured before the update.
                self.registry.update(spk.name, voice=replacement)
                fixed.append({"speaker": spk.name, "from": old, "to": replacement})
        if fixed:
            self.registry.save()
        return {"fixed": fixed, "engine_voices": len(voices)}

    def status(self) -> dict[str, Any]:
        qm = self.qwen_mgr.status()
        voices = self.voices.voice_options()
        voice_set = set(voices)
        stale = [
            {"speaker": spk.name, "voice": spk.voice}
            for spk in self.registry.all()
            if spk.voice and spk.voice not in voice_set
        ]
        imp = self.qwen_mgr.import_status()
        luna_state = self.luna.state() if self.luna else {}
        hook_host, hook_port = luna_probe.parse_ws_endpoint(settings.luna_ws_url)
        voice_used: dict[str, list[str]] = {}
        for spk in self.registry.all():
            if spk.voice:
                voice_used.setdefault(spk.voice, []).append(spk.name)
        return {
            "server": "running",
            "qwen": bool(qm["online"]),
            "qwen_mgr": qm,
            "voices": voices,
            "stale_mappings": stale,
            "voice_used_by": voice_used,
            "import_status": imp,
            "game": self.games.active(),
            "games": self.games.list_games(),
            "hook_mode": self._hook_mode(),
            "hook_host": hook_host,
            "hook_port": hook_port,
            "hook_clients": int(luna_state.get("clients", 0)),
            "hook_dropped": int(luna_state.get("dropped", 0)),
            "hook_last_raw": str(luna_state.get("last_raw", "")),
            "clipboard": self.clipboard.is_running() if self.clipboard else False,
            "luna": self.luna.is_running() if self.luna else False,
            "luna_connected": bool(self.luna and self.luna.connected),
            "luna_url": settings.luna_ws_url,
            "queue_size": self.player.queue_size(),
            "streaming": self.player.is_streaming(),
            "keep_warm": self.player.keep_warm_active(),
            "current": str(self.player.current()) if self.player.current() else None,
            "cache_enabled": self.voices.cache_enabled,
            "speaker_count": len(self.registry.names()),
        }

    def _emit(self, event: Event) -> None:
        self._event_history.append(event)
        if len(self._event_history) > 200:
            self._event_history = self._event_history[-200:]

    def recent_events(self, limit: int = 100) -> list[dict[str, object]]:
        return [{"type": e.type, "payload": e.payload} for e in self._event_history[-limit:]]


_runtime: NovaApp | None = None


def get_runtime() -> NovaApp:
    if _runtime is None:
        raise RuntimeError("NovaTTS runtime not initialized")
    return _runtime


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global _runtime
    _runtime = NovaApp()
    _runtime.start()
    try:
        yield
    finally:
        _runtime.stop()
        _runtime = None


app = FastAPI(title="NovaTTS", version="0.1.0", lifespan=lifespan)
app.include_router(cutter_router)
app.add_middleware(
    CORSMiddleware,
    # Windows WebView2 serves the bundled frontend from http://tauri.localhost,
    # Linux uses tauri://localhost and bundled https://*.tauri.local builds.
    allow_origins=[
        "http://localhost:1420",
        "http://127.0.0.1:1420",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ],
    allow_origin_regex=r"https?://(?:[\w-]+\.)*tauri\.local(?:host)?(?::\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------


@app.get("/health")
async def health() -> dict[str, Any]:
    rt = get_runtime()
    return {"status": "ok", "qwen": rt.qwen.is_available()}


@app.get("/games")
async def list_games() -> dict[str, Any]:
    rt = get_runtime()
    return {"active": rt.games.active(), "games": rt.games.list_games(), "folders": rt.games.links()}


@app.post("/games")
async def create_game(body: GameBody) -> dict[str, Any]:
    rt = get_runtime()
    name = rt.games.ensure_game(body.name)
    return {"game": name, "games": rt.games.list_games()}


@app.post("/games/active")
async def set_active_game(body: GameBody) -> dict[str, Any]:
    rt = get_runtime()
    if body.name.strip():
        rt.games.ensure_game(body.name)
    return rt.switch_game(body.name)


@app.get("/games/{name}/speakers")
async def game_speakers(name: str) -> dict[str, Any]:

    from .registry.speakers import SpeakerRegistry as _SR

    rt = get_runtime()
    reg = _SR(rt.games.speakers_path(name))
    return {"game": name, "speakers": reg.to_dict()}


class FolderBody(BaseModel):
    folder: str = Field(..., min_length=1)


@app.post("/games/{name}/link")
async def link_game(name: str, body: FolderBody) -> dict[str, Any]:
    """Link a game to its folder: keep speakers.json (and the auto-forward
    target) with the game. The clipboard helper is installed only for RenPy
    games; Luna/Unity/Godot games just get their own data folder."""
    rt = get_runtime()
    try:
        result = rt.games.set_link(name, body.folder)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Link failed: {exc}") from exc
    if rt.games.active() == result["game"]:
        with suppress(Exception):
            rt.switch_game(result["game"])
    return {"status": "linked", **result}


@app.delete("/games/{name}/link")
async def unlink_game(name: str) -> dict[str, Any]:
    """Drop a folder link; the game falls back to data-dir storage."""
    rt = get_runtime()
    removed = rt.games.remove_link(name)
    if rt.games.active() == removed:
        with suppress(Exception):
            rt.switch_game(removed)
    return {"status": "unlinked", "game": removed}


@app.get("/blacklist")
async def get_blacklist() -> dict[str, Any]:
    rt = get_runtime()
    return rt.blacklist.to_dict()


@app.post("/blacklist")
async def set_blacklist(body: BlacklistBody) -> dict[str, Any]:
    rt = get_runtime()
    rt.blacklist.set(custom_words=body.custom_words, enabled_presets=body.enabled_presets)
    return rt.blacklist.to_dict()


@app.get("/emotions")
async def get_emotions() -> dict[str, Any]:
    return get_runtime().emotions.to_dict()


@app.post("/emotions/reload")
async def reload_emotions() -> dict[str, Any]:
    rt = get_runtime()
    rt.emotions.reload()
    return rt.emotions.to_dict()


@app.post("/emotions/alias")
async def add_emotion_alias(body: EmotionAliasBody) -> dict[str, Any]:
    import json

    rt = get_runtime()
    rt.emotions.aliases[body.expr.lower().strip()] = body.tag.lower().strip()
    from pathlib import Path as _P

    p = _P(rt.emotions.aliases_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rt.emotions.aliases, indent=2), encoding="utf-8")
    rt.emotions.reload()
    return rt.emotions.to_dict()


@app.delete("/emotions/alias/{expr:path}")
async def delete_emotion_alias(expr: str) -> dict[str, Any]:
    import json

    rt = get_runtime()
    key = expr.lower().strip()
    if key in rt.emotions.aliases:
        del rt.emotions.aliases[key]
        from pathlib import Path as _P

        p = _P(rt.emotions.aliases_file)
        p.write_text(json.dumps(rt.emotions.aliases, indent=2), encoding="utf-8")
        rt.emotions.reload()
    return rt.emotions.to_dict()


@app.get("/status")
async def status() -> dict[str, Any]:
    return get_runtime().status()


@app.get("/events")
async def events(limit: int = 100) -> list[dict[str, object]]:
    return get_runtime().recent_events(limit)


# ----------------------------------------------------------------------
# LunaTranslator hook (external GPL process — see AGENTS.md)
# ----------------------------------------------------------------------


@app.get("/luna/status")
def luna_status() -> dict[str, Any]:
    """Luna connection state plus process/port detection for the GUI.

    Sync on purpose: the TCP probe and process scan are blocking, so FastAPI
    runs this in its threadpool instead of on the event loop.
    """
    return get_runtime().luna_status()


@app.get("/hook/names")
def hook_names() -> dict[str, Any]:
    """Speaker names the hook delivered, with a registered flag."""
    return {"names": get_runtime().hook_names()}


@app.post("/luna/reconnect")
def luna_reconnect() -> dict[str, Any]:
    """Drop the websocket and reconnect (after starting or restarting Luna)."""
    return get_runtime().reconnect_luna()


@app.post("/luna/launch")
def luna_launch() -> dict[str, Any]:
    """Start the user-configured LunaTranslator executable, if any."""
    return get_runtime().launch_luna()


@app.get("/luna/games")
def luna_games_route() -> dict[str, Any]:
    """Running game windows plus the games in Luna's own game manager.

    Sync on purpose: window enumeration and reading Luna's game list block, so
    FastAPI runs this in its threadpool.
    """
    return get_runtime().luna_games()


@app.post("/luna/start-game")
def luna_start_game(body: StartLunaGameBody) -> dict[str, Any]:
    """Start LunaTranslator together with one of its games (``--Exec``)."""
    return get_runtime().start_luna_game(body.uid)


@app.post("/luna/focus")
def luna_focus() -> dict[str, Any]:
    """Raise a running LunaTranslator window so the user can attach the game."""
    return get_runtime().focus_luna()


@app.post("/speak")
async def speak(body: SpeakBody) -> dict[str, Any]:
    return get_runtime().speak(
        SpeakRequest(
            text=body.text,
            speaker=body.speaker,
            instruct=body.instruct,
            emotion=body.emotion,
            voice=body.voice,
        )
    )


@app.get("/speakers")
async def list_speakers() -> dict[str, Any]:
    rt = get_runtime()
    data = rt.registry.to_dict()
    data["fallback"] = rt.registry.fallback_speaker
    return data


@app.post("/speakers")
async def create_speaker(body: SpeakerCreateBody) -> dict[str, Any]:
    from .tts.voice_manager import default_voice_for_new_speaker

    rt = get_runtime()
    try:
        is_new = body.name not in rt.registry.names()
        speaker = rt.registry.register(body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if is_new:
        # Same unused-female-first default as clipboard auto-discovery; the
        # GUI select can always replace it (e.g. with an M- male voice).
        try:
            taken = {spk.voice for spk in rt.registry.all() if spk.voice}
            suggestion = default_voice_for_new_speaker(rt.voices.voice_options(), taken)
        except Exception:
            suggestion = ""
        if suggestion:
            updated = rt.registry.update(body.name, voice=suggestion)
            if updated is not None:
                speaker = updated
    rt.registry.save()
    if rt.clipboard:
        rt.clipboard.set_known_speakers(rt.registry.names())
    if rt.luna:
        rt.luna.set_known_speakers(rt.registry.names())
    return speaker.to_dict()


@app.get("/speakers/candidates")
async def speaker_candidates() -> dict[str, Any]:
    """Loose ``Name: ...`` prefixes the strict parsers did not accept.

    These are proposals for the Characters screen: the name is cut off at
    the colon (the rest of the line is never stored) and pressing the link
    button registers it as a character. Nothing is auto-registered here.
    """
    return {"candidates": get_runtime().speaker_candidates()}


@app.post("/speakers/fix-missing")
async def fix_missing_voices(body: SpeakerFixBody) -> dict[str, Any]:
    """Manual round-robin reassign of characters with missing voices.

    Empty ``speaker`` fixes every stale mapping at once; a name fixes just
    that character. The new mapping is saved to the registry immediately.
    """
    return get_runtime().fix_missing_voices(body.speaker)


@app.post("/speakers/{name:path}/rename")
async def rename_speaker(name: str, body: SpeakerRenameBody) -> dict[str, Any]:
    rt = get_runtime()
    renamed = rt.registry.rename(name, body.new_name)
    if renamed is None:
        raise HTTPException(status_code=400, detail=f"Cannot rename {name!r} to {body.new_name!r}")
    rt.registry.save()
    return renamed.to_dict()


@app.post("/speakers/{name:path}/alias")
async def alias_speaker(name: str, body: SpeakerAliasBody) -> dict[str, Any]:
    rt = get_runtime()
    spk = rt.registry.alias(name, body.alias)
    if spk is None:
        raise HTTPException(status_code=400, detail=f"Cannot alias {name!r} as {body.alias!r}")
    rt.registry.save()
    return spk.to_dict()


@app.patch("/speakers/{name:path}")
async def update_speaker(name: str, body: SpeakerPatchBody) -> dict[str, Any]:
    rt = get_runtime()
    updated = rt.registry.update(name, voice=body.voice)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Speaker {name!r} not found")
    rt.registry.save()
    return updated.to_dict()


@app.delete("/speakers/{name:path}")
async def delete_speaker(name: str) -> dict[str, Any]:
    rt = get_runtime()
    removed = rt.registry.remove(name)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Speaker {name!r} not found")
    rt.registry.save()
    return {"deleted": name}


@app.post("/test-tts")
async def test_tts() -> dict[str, Any]:
    """Sanity check: synthesize a short line through the default voice."""
    rt = get_runtime()
    try:
        path = rt.voices.synthesize(
            Dialogue(speaker=None, text="The quick brown fox jumps over the lazy dog", source="api"),
            voice_override=None,
        )
        return {"status": "ok", "file": str(path), "size": path.stat().st_size}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Test TTS failed: {exc}") from exc


@app.get("/voices")
async def list_voices() -> dict[str, Any]:
    rt = get_runtime()
    return {"voices": rt.voices.voice_options(), "qwen_online": rt.qwen.is_available()}


@app.post("/voices")
async def clone_voice(body: VoiceCloneBody) -> dict[str, Any]:
    """Clone a voice on the Qwen engine from a base64 WAV sample."""
    import base64

    rt = get_runtime()
    if not rt.qwen.is_available():
        raise HTTPException(status_code=502, detail="Qwen engine is offline")
    try:
        raw = base64.b64decode(body.wav_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 payload") from exc
    rt.voices.register_voice(body.name, raw, ref_text=body.ref_text)
    return {"status": "ok", "voice": body.name, "bytes": len(raw)}


@app.delete("/voices/{name:path}")
async def delete_voice(name: str) -> dict[str, Any]:
    rt = get_runtime()
    if not rt.qwen.is_available():
        raise HTTPException(status_code=502, detail="Qwen engine is offline")
    try:
        rt.voices.delete_voice(name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "ok", "deleted": name}


@app.get("/qwen/status")
async def qwen_status() -> dict[str, Any]:
    return get_runtime().qwen_mgr.status()


@app.post("/qwen/start")
async def qwen_start() -> dict[str, Any]:
    rt = get_runtime()
    try:
        return rt.qwen_mgr.start()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/qwen/stop")
async def qwen_stop() -> dict[str, Any]:
    return get_runtime().qwen_mgr.stop()


@app.post("/qwen/import-samples")
async def qwen_import_samples() -> dict[str, Any]:
    rt = get_runtime()
    if not rt.qwen.is_available():
        raise HTTPException(status_code=502, detail="Qwen engine is offline")
    from pathlib import Path

    from .config import settings as _s
    from .tts.qwen import Qwen3Backend as _QB
    from .tts.spk_rvq import collect_pairs, collect_wavs, register_pair, register_sample

    src = Path(_s.qwen_samples_dir)
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"Samples dir not found: {src}")
    qb = _QB()
    existing = set(qb.list_voices())
    # Pairs register verbatim even when the source .wav is gone; wavs
    # without a pair fall back to server-side extraction.
    pairs = [ref for ref in collect_pairs(src) if ref.name not in existing]
    wavs = [w for w in collect_wavs(src) if w.stem not in existing]
    ok = 0
    failed: list[str] = []
    for ref in pairs:
        try:
            register_pair(qb, ref)
            ok += 1
        except Exception as exc:
            failed.append(f"{ref.name}: {exc}")
    for wav in wavs:
        try:
            register_sample(qb, wav)
            ok += 1
        except Exception as exc:
            failed.append(f"{wav.stem}: {exc}")
    return {
        "imported": ok,
        "pairs": len(pairs),
        "wavs": len(wavs),
        "failed": failed,
        "total": len(pairs) + len(wavs),
    }


@app.post("/qwen/convert-samples")
async def qwen_convert_samples(force: bool = False) -> dict[str, Any]:
    """Pre-extract .spk/.rvq voice references for the samples dir.

    Runs qwen-codec.exe for every wav that lacks a complete pair (or all
    wavs with ``?force=1``). Registration at the next engine start then
    uploads the latents verbatim instead of re-extracting them on the GPU.
    """
    from .tts.spk_rvq import convert_samples_dir

    src = Path(settings.qwen_samples_dir)
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"Samples dir not found: {src}")
    summary = convert_samples_dir(src, force=force)
    summary["dir"] = str(src)
    if summary["errors"]:
        log.warning("qwen/convert-samples errors: %s", summary["errors"])
    summary["import_status"] = get_runtime().qwen_mgr.import_status()
    return summary


# ----------------------------------------------------------------------
# Voice design (qwen-talker-*-voicedesign via qwen-tts CLI, los van tts-server)
# ----------------------------------------------------------------------


@app.get("/voice-design/status")
async def voice_design_status() -> dict[str, Any]:
    from . import voice_design as _vd

    return dict(_vd.status())


@app.post("/voice-design/generate")
async def voice_design_generate(body: VoiceDesignBody) -> dict[str, Any]:
    from . import voice_design as _vd
    from .config import settings as _s

    if not _s.voice_design_enabled:
        raise HTTPException(status_code=403, detail="Voice-design staat uit — zet het aan onder Settings → Voice Design.")
    try:
        path = _vd.generate(
            text=body.text,
            instruct=body.instruct,
            language=body.language,
            seed=body.seed,
            temperature=body.temperature,
            top_k=body.top_k,
            top_p=body.top_p,
            save_name=body.save_name,
        )
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "ok", "file": path.name, "size": path.stat().st_size}


@app.get("/voice-design/files")
async def voice_design_files() -> dict[str, Any]:
    from . import voice_design as _vd

    return {"files": _vd.list_files(), "dir": str(_vd.out_dir())}


@app.get("/voice-design/audio/{name}")
async def voice_design_audio(name: str) -> Any:
    from fastapi.responses import FileResponse

    from . import voice_design as _vd

    safe = name.strip().replace("/", "").replace("\\", "")
    path = _vd.out_dir() / safe
    if not path.is_file() or path.suffix.lower() != ".wav":
        raise HTTPException(status_code=404, detail=f"Design-bestand niet gevonden: {name}")
    return FileResponse(str(path), media_type="audio/wav", filename=path.name)


@app.delete("/voice-design/files/{name}")
async def voice_design_delete(name: str) -> dict[str, Any]:
    from . import voice_design as _vd

    try:
        ok = _vd.delete_file(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail=f"Design-bestand niet gevonden: {name}")
    return {"status": "ok", "deleted": name}


@app.post("/voice-design/promote")
async def voice_design_promote(body: VoiceDesignPromoteBody) -> dict[str, Any]:
    from . import voice_design as _vd
    from .config import settings as _s

    if not _s.voice_design_enabled:
        raise HTTPException(status_code=403, detail="Voice-design staat uit — zet het aan onder Settings → Voice Design.")
    try:
        return {"status": "ok", **_vd.promote_to_samples(body.file, body.voice_name)}
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class VoiceDesignSpeedBody(BaseModel):
    file: str = Field(..., min_length=1)
    speed: float = Field(..., ge=0.25, le=2.0)


@app.post("/voice-design/render-speed")
async def voice_design_render_speed(body: VoiceDesignSpeedBody) -> dict[str, Any]:
    """Bewaar een design-WAV op gehoorde afspeelsnelheid als nieuw bestand."""
    from . import voice_design as _vd
    from .config import settings as _s

    if not _s.voice_design_enabled:
        raise HTTPException(status_code=403, detail="Voice-design staat uit — zet het aan onder Settings → Voice Design.")
    try:
        path = _vd.render_speed(body.file, body.speed)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "ok", "file": path.name, "size": path.stat().st_size, "speed": body.speed}


@app.post("/shutdown")
async def shutdown() -> dict[str, Any]:
    import contextlib
    import os
    import threading
    import time

    rt = get_runtime()

    def _graceful() -> None:
        # Events/worker teardown + cache clear, then hard-exit.
        # (This ran in a worker thread and called asyncio.get_event_loop(),
        #  which raises "no current event loop in thread" on py>=3.12, so
        #  os._exit never fired and the process stayed alive after the GUI
        #  closed. Teardown first, a short grace period so the HTTP response
        #  can flush, then os._exit guarantees the process dies.)
        with contextlib.suppress(Exception):
            rt.qwen_mgr.stop()
        if rt._running:
            rt.stop()
        time.sleep(0.3)
        os._exit(0)

    threading.Thread(target=_graceful, daemon=True).start()
    return {"status": "shutting_down"}


@app.post("/voices/{name:path}/preview")
async def preview_voice(name: str, body: SpeakBody) -> dict[str, Any]:
    """Preview a voice without changing any speaker mapping."""
    from .text_clean import clean_emotion_text, has_speakable_text

    rt = get_runtime()
    # "Aah!" cleans down to "!" — truthy, but nothing a voice can pronounce.
    text = clean_emotion_text(body.text.strip(), rt.emotions.aliases, settings.emotion_speak_words)
    if not has_speakable_text(text):
        text = "The quick brown fox jumps over the lazy dog"
    try:
        path = rt.voices.synthesize(Dialogue(speaker=None, text=text, source="api"), voice_override=name)
        rt.player.enqueue_interrupt(path)
        return {"status": "ok", "voice": name, "file": path.name, "size": path.stat().st_size}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/clipboard-log/open")
async def open_clipboard_log() -> dict[str, Any]:
    """Open the raw clipboard log file in the OS default viewer."""
    import os
    import subprocess
    import sys

    rt = get_runtime()
    if not rt.clipboard:
        return {"status": "noop", "path": ""}
    log_path = rt.clipboard.raw_log.path
    if not log_path.exists():
        raise HTTPException(status_code=404, detail=f"No clipboard log yet at {log_path}")
    try:
        if sys.platform == "win32":
            os.startfile(str(log_path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(log_path)])
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to open log: {exc}") from exc
    return {"status": "ok", "path": str(log_path)}


@app.post("/clipboard-log/clear")
async def clear_clipboard_log() -> dict[str, Any]:
    """Delete the raw clipboard log (GUI action, no server shutdown needed)."""
    rt = get_runtime()
    if not rt.clipboard:
        return {"status": "noop"}
    rt.clipboard.raw_log.clear()
    return {"status": "cleared"}


# ----------------------------------------------------------------------
# OpenAI-compatible TTS endpoint (for Open-WebUI integration)
# ----------------------------------------------------------------------

# Model→profiel mapping: model name → (emotion, instruct_hint)
_OPENAI_MODEL_PROFILES = {
    "nova-fast": {"emotion": "neutral", "instruct": ""},
    "nova-balanced": {"emotion": "neutral", "instruct": "Speak naturally and clearly."},
    "nova-expressive": {"emotion": "default", "instruct": "Speak with emotion and expression."},
}


def _resolve_openai_profile(model: str) -> dict[str, str]:
    """Map OpenAI model name to emotion/instruct profile."""
    profile = _OPENAI_MODEL_PROFILES.get(model.lower(), _OPENAI_MODEL_PROFILES["nova-balanced"])
    return profile


@app.post("/v1/audio/speech")
async def openai_speech(body: OpenAISpeechBody) -> Any:
    """OpenAI-compatible text-to-speech endpoint.

    Accepts the same request format as OpenAI's /v1/audio/speech API.
    Returns audio data in the requested format (mp3, opus, aac, flac, wav, pcm).

    Example:
        POST /v1/audio/speech
        {
            "model": "nova-balanced",
            "input": "Hello, world!",
            "voice": "default",
            "response_format": "mp3"
        }
    """
    from fastapi.responses import StreamingResponse

    from .audio_convert import convert_audio, get_mime_type

    rt = get_runtime()

    # Validate text length
    text = body.input.strip()
    if not text:
        raise HTTPException(status_code=400, detail="input cannot be empty")
    if len(text) > 4096:
        raise HTTPException(status_code=400, detail="input exceeds 4096 characters")

    # Validate response format
    format_name = body.response_format.lower().strip()
    supported_formats = ["mp3", "opus", "aac", "flac", "wav", "pcm"]
    if format_name not in supported_formats:
        raise HTTPException(
            status_code=400,
            detail=f"response_format '{format_name}' not supported. Supported: {', '.join(supported_formats)}",
        )

    # Validate speed
    if not 0.25 <= body.speed <= 4.0:
        raise HTTPException(status_code=400, detail="speed must be between 0.25 and 4.0")

    # Resolve model profile (emotion, instruct hint)
    profile = _resolve_openai_profile(body.model)
    instruct = body.instructions or profile["instruct"]

    # Synthesize
    try:
        dialogue = Dialogue(
            speaker=None,
            text=text,
            source="openai-api",
            instruct=instruct,
        )
        # Synthesize with the voice override
        path = rt.voices.synthesize(dialogue, voice_override=body.voice)
    except Exception as exc:
        log.error("OpenAI TTS synthesis failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Synthesis failed: {exc}") from exc

    # Convert to requested format if not WAV
    try:
        audio_data = path.read_bytes() if format_name == "wav" else convert_audio(path, format_name)
    except Exception as exc:
        log.error("Audio format conversion failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Format conversion failed: {exc}") from exc

    # Return audio stream
    mime_type = get_mime_type(format_name)
    return StreamingResponse(
        iter([audio_data]),
        media_type=mime_type,
        headers={"Content-Disposition": f"attachment; filename=speech.{format_name}"},
    )


# ----------------------------------------------------------------------
# Settings (paths configurable from GUI)
# ----------------------------------------------------------------------


_SETTINGS_ENV_MAP: dict[str, str] = {
    "qwen_bin": "NOVATTS_QWEN_BIN",
    "qwen_model": "NOVATTS_QWEN_MODEL",
    "qwen_codec": "NOVATTS_QWEN_CODEC",
    "qwen_codec_bin": "NOVATTS_QWEN_CODEC_BIN",
    "qwen_voicedesign_model": "NOVATTS_QWEN_VOICEDESIGN_MODEL",
    "qwen_tts_bin": "NOVATTS_QWEN_TTS_BIN",
    "voice_design_dir": "NOVATTS_VOICE_DESIGN_DIR",
    "voice_design_enabled": "NOVATTS_VOICE_DESIGN_ENABLED",
    "qwen_url": "NOVATTS_QWEN_URL",
    "qwen_default_voice": "NOVATTS_QWEN_DEFAULT_VOICE",
    "qwen_samples_dir": "NOVATTS_QWEN_SAMPLES_DIR",
    "qwen_samples_dirs_extra": "NOVATTS_QWEN_SAMPLES_DIRS_EXTRA",
    "emotion_sounds_dir": "NOVATTS_EMOTION_SOUNDS_DIR",
    "qwen_timeout": "NOVATTS_QWEN_TIMEOUT",
    "qwen_extra_args": "NOVATTS_QWEN_EXTRA_ARGS",
    "qwen_autostart": "NOVATTS_QWEN_AUTOSTART",
    "qwen_auto_import_samples": "NOVATTS_QWEN_AUTO_IMPORT_SAMPLES",
    "poll_interval": "NOVATTS_POLL_INTERVAL",
    "hook_mode": "NOVATTS_HOOK_MODE",
    "luna_ws_url": "NOVATTS_LUNA_WS_URL",
    "luna_exe": "NOVATTS_LUNA_EXE",
    "hook_dedup_window": "NOVATTS_HOOK_DEDUP_WINDOW",
    "actor_names": "NOVATTS_ACTOR_NAMES",
    "auto_forward_enabled": "NOVATTS_AUTO_FORWARD_ENABLED",
    "auto_forward_target": "NOVATTS_AUTO_FORWARD_TARGET",
    "auto_forward_delay": "NOVATTS_AUTO_FORWARD_DELAY",
    "auto_forward_hotkey": "NOVATTS_AUTO_FORWARD_HOTKEY",
    "auto_forward_capture_hotkey": "NOVATTS_AUTO_FORWARD_CAPTURE_HOTKEY",
    "strip_renpy_accessibility": "NOVATTS_STRIP_RENPY_ACCESSIBILITY",
}


def _as_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


_SETTINGS_FIELD_TYPES: dict[str, Callable[[str], Any]] = {
    "qwen_timeout": float,
    "poll_interval": float,
    "hook_dedup_window": float,
    "auto_forward_delay": float,
    "auto_forward_enabled": _as_bool,
    "voice_design_enabled": _as_bool,
    "qwen_autostart": _as_bool,
    "qwen_auto_import_samples": _as_bool,
    "strip_renpy_accessibility": _as_bool,
}


def _settings_snapshot() -> dict[str, Any]:
    return {
        "qwen_bin": settings.qwen_bin,
        "qwen_model": settings.qwen_model,
        "qwen_codec": settings.qwen_codec,
        "qwen_codec_bin": settings.qwen_codec_bin,
        "qwen_voicedesign_model": settings.qwen_voicedesign_model,
        "qwen_tts_bin": settings.qwen_tts_bin,
        "voice_design_dir": str(settings.voice_design_dir),
        "voice_design_enabled": settings.voice_design_enabled,
        "qwen_url": settings.qwen_url,
        "qwen_default_voice": settings.qwen_default_voice,
        "qwen_samples_dir": settings.qwen_samples_dir,
        "qwen_samples_dirs_extra": settings.qwen_samples_dirs_extra,
        "emotion_sounds_dir": settings.emotion_sounds_dir,
        "qwen_timeout": settings.qwen_timeout,
        "qwen_extra_args": settings.qwen_extra_args,
        "poll_interval": settings.poll_interval,
        "hook_mode": settings.hook_mode,
        "luna_ws_url": settings.luna_ws_url,
        "luna_exe": settings.luna_exe,
        "hook_dedup_window": settings.hook_dedup_window,
        "actor_names": settings.actor_names,
        "qwen_autostart": settings.qwen_autostart,
        "qwen_auto_import_samples": settings.qwen_auto_import_samples,
        "auto_forward_enabled": settings.auto_forward_enabled,
        "auto_forward_target": settings.auto_forward_target,
        "auto_forward_delay": settings.auto_forward_delay,
        "auto_forward_hotkey": settings.auto_forward_hotkey,
        "auto_forward_capture_hotkey": settings.auto_forward_capture_hotkey,
        "strip_renpy_accessibility": settings.strip_renpy_accessibility,
    }


def _settings_path_status() -> dict[str, dict[str, Any]]:
    from .tts.spk_rvq import codec_bin_path

    checks: dict[str, Path | str] = {
        "qwen_bin": Path(settings.qwen_bin) if settings.qwen_bin else Path(),
        "qwen_model": Path(settings.qwen_model) if settings.qwen_model else Path(),
        "qwen_codec": Path(settings.qwen_codec) if settings.qwen_codec else Path(),
        "qwen_codec_bin": codec_bin_path() if settings.qwen_bin else Path(),
        "qwen_samples_dir": Path(settings.qwen_samples_dir) if settings.qwen_samples_dir else Path(),
        "emotion_sounds_dir": Path(settings.emotion_sounds_dir) if settings.emotion_sounds_dir else Path(),
    }
    out: dict[str, dict[str, Any]] = {}
    for key, p in checks.items():
        if isinstance(p, Path) and str(p):
            out[key] = {"path": str(p), "exists": p.exists()}
        else:
            out[key] = {"path": str(p) if str(p) else "", "exists": False}
    return out


@app.get("/settings")
async def get_settings() -> dict[str, Any]:
    return {
        "settings": _settings_snapshot(),
        "path_status": _settings_path_status(),
        "env_file": str(BACKEND_DIR / ".env"),
    }


_SETUP_PATH_FIELDS = ("qwen_bin", "qwen_model", "qwen_codec", "qwen_codec_bin", "qwen_samples_dir")


@app.get("/setup/defaults")
async def setup_defaults() -> dict[str, Any]:
    """Suggested paths for the first-run setup screen.

    These come from the *compiled* defaults, never from the current .env, so a
    stale or machine-specific .env can never be proposed to a new user.
    """
    fields = Settings.model_fields
    paths: dict[str, dict[str, Any]] = {}
    for name in _SETUP_PATH_FIELDS:
        field = fields.get(name)
        suggested = "" if field is None or field.default is None else str(field.default)
        exists = False
        if suggested:
            try:
                exists = Path(suggested).exists()
            except OSError:
                exists = False
        paths[name] = {"suggested": suggested, "exists": exists}
    return {
        "platform": sys.platform,
        "env_file": str(BACKEND_DIR / ".env"),
        "paths": paths,
    }


@app.post("/settings")
async def update_settings(body: SettingsBody) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True)
    if not updates:
        return {"status": "noop", "settings": _settings_snapshot(), "path_status": _settings_path_status()}
    _persist_settings(updates)
    if any(k.startswith("auto_forward_") for k in updates):
        _apply_auto_forward_settings()
    if any(k in {"hook_mode", "luna_ws_url", "actor_names"} for k in updates):
        _apply_hook_settings()
    return {"status": "saved", "settings": _settings_snapshot(), "path_status": _settings_path_status()}


def _apply_auto_forward_settings() -> None:
    """Push persisted auto-forward settings into the live runner."""
    if _runtime is None:
        return
    af = _runtime.auto_forward
    af.target = _runtime.effective_auto_forward_target()
    af.delay = max(0.1, float(settings.auto_forward_delay))
    af.set_hotkey(settings.auto_forward_hotkey)
    af.set_capture_hotkey(settings.auto_forward_capture_hotkey)
    af.set_enabled(bool(settings.auto_forward_enabled))


def _apply_hook_settings() -> None:
    """Restart the input adapters after a hook mode/URL change."""
    if _runtime is None:
        return
    with suppress(Exception):
        _runtime._sync_adapters()


def _persist_settings(updates: dict[str, Any]) -> None:
    """Apply settings to the live object and write them to backend/.env."""
    env_path = BACKEND_DIR / ".env"
    lines: list[str] = []
    if env_path.exists():
        try:
            lines = env_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            lines = []

    for field, value in updates.items():
        env_key = _SETTINGS_ENV_MAP.get(field)
        if env_key is None:
            continue
        str_val = str(value)
        cast = _SETTINGS_FIELD_TYPES.get(field)
        if cast is not None:
            try:
                typed: Any = cast(str_val)
                setattr(settings, field, typed)
            except Exception:
                setattr(settings, field, value)
        else:
            setattr(settings, field, str_val)
        found = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith(env_key + "=") or stripped.startswith(env_key + " "):
                lines[i] = f"{env_key}={str_val}"
                found = True
                break
        if not found:
            lines.append(f"{env_key}={str_val}")

    try:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to write .env: {exc}") from exc


# ----------------------------------------------------------------------
# Auto-forward (RenPy Space)
# ----------------------------------------------------------------------


class AutoForwardBody(BaseModel):
    enabled: bool | None = None
    target: str | None = None
    delay: float | None = Field(default=None, ge=0.1, le=30.0)
    hotkey: str | None = None
    capture_hotkey: str | None = None


def _auto_forward_status() -> dict[str, Any]:
    """Status payload shared by every auto-forward endpoint.

    ``hotkey_options`` is kept for older GUI builds that rendered a hotkey
    picker from this response. Both binding pickers (toggle and capture) use
    the same list of supported keys.
    """
    rt = get_runtime()
    data = rt.auto_forward.status()
    data["hotkey_options"] = list(HOTKEY_OPTIONS)
    data["capture_hotkey_options"] = list(HOTKEY_OPTIONS)
    # Where the shown target is persisted: with the active game or globally.
    data["target_game"] = rt.games.active()
    data["target_saved_for_game"] = bool(
        rt.games.active() and rt.games.auto_forward_window() is not None
    )
    return data


# Both paths are registered: newer GUIs use ``/auto-forward`` while older
# builds still call ``/auto-forward/status``.
@app.get("/auto-forward")
@app.get("/auto-forward/status")
async def auto_forward_status() -> dict[str, Any]:
    return _auto_forward_status()


@app.post("/auto-forward")
@app.post("/auto-forward/config")
async def set_auto_forward(body: AutoForwardBody) -> dict[str, Any]:
    rt = get_runtime()
    af = rt.auto_forward
    updates: dict[str, Any] = {}
    target_changed = False
    if body.target is not None:
        af.target = body.target.strip().lower()
        target_changed = True
    if body.delay is not None:
        af.delay = max(0.1, float(body.delay))
        updates["auto_forward_delay"] = af.delay
    if body.enabled is not None:
        af.set_enabled(body.enabled)
        updates["auto_forward_enabled"] = af.enabled
    if body.hotkey is not None:
        hotkey = body.hotkey.upper().strip()
        if af.set_hotkey(hotkey):
            updates["auto_forward_hotkey"] = hotkey
    if body.capture_hotkey is not None:
        hotkey = body.capture_hotkey.upper().strip()
        if af.set_capture_hotkey(hotkey):
            updates["auto_forward_capture_hotkey"] = hotkey
    if updates:
        _persist_settings(updates)
    if target_changed:
        rt.store_auto_forward_target()
    return _auto_forward_status()


@app.post("/auto-forward/toggle")
async def toggle_auto_forward() -> dict[str, Any]:
    rt = get_runtime()
    enabled = rt.auto_forward.toggle()
    _persist_settings({"auto_forward_enabled": enabled})
    return _auto_forward_status()


@app.post("/auto-forward/capture")
async def capture_auto_forward_target() -> dict[str, Any]:
    rt = get_runtime()
    title = rt.auto_forward.capture_foreground()
    if title:
        rt.store_auto_forward_target()
    return {"title": title, **_auto_forward_status()}


@app.get("/auto-forward/windows")
async def list_auto_forward_windows() -> dict[str, Any]:
    return {"windows": get_runtime().auto_forward.list_windows()}


@app.post("/auto-forward/test")
async def test_auto_forward() -> dict[str, Any]:
    return get_runtime().auto_forward.test_advance()


if __name__ == "__main__":
    import uvicorn

    from novatts.logconf import setup_logging

    setup_logging()
    uvicorn.run("novatts.main:app", host=settings.host, port=settings.port)
