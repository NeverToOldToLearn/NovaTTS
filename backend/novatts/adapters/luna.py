"""LunaTranslator websocket adapter.

LunaTranslator runs a small HTTP/websocket server on its configured
listening port (default 2333) while the application is open. The endpoint
``/api/ws/text/origin`` streams every freshly captured line as a plain
UTF-8 text frame. Simply connecting is enough to enable Luna's websocket
outputer, so no extra Luna configuration is required beyond keeping the
server reachable (``networktcpenable``).

The server may not be running (Luna closed, another port, or the user still
on the clipboard route), so this adapter reconnects quietly with backoff and
never lets an error escape into the host process.

Nothing here binds or loads LunaHook: the GPL extractor stays an external
process (see ``AGENTS.md``) and this adapter only reads its websocket.

:meth:`LunaAdapter.state` is what the GUI's Luna card renders: connection
state, frame counters, the last raw payload, the last parsed line, and every
speaker name seen so far (so unregistered characters can be spotted without
digging through the live log).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable

from ..blacklist import is_renpy_exception
from ..config import settings
from ..models import Dialogue
from ..parser.luna import LunaParser, has_hook_markup
from .base import DialogueCallback, FilteredCallback, InputAdapter

log = logging.getLogger(__name__)


class LunaAdapter(InputAdapter):
    """Client for LunaTranslator's ``/api/ws/text/origin`` stream."""

    def __init__(
        self,
        on_dialogue: DialogueCallback,
        on_filtered: FilteredCallback | None = None,
        url: str = "",
    ) -> None:
        super().__init__(on_dialogue, on_filtered)
        self.url = (url or settings.luna_ws_url).strip()
        self.parser = LunaParser(name_codes=settings.actor_names)
        self._thread: threading.Thread | None = None
        self._running = False
        self._connected = False
        self._last_key: tuple[str | None, str] | None = None
        self._last_raw = ""
        self.client_count = 0

        # Diagnostics for the GUI. Touched from the listener thread and read
        # from FastAPI's threadpool, so every read/write goes through the lock.
        self._stats_lock = threading.Lock()
        self.last_raw = ""
        self.last_line: dict[str, object] | None = None
        self.last_filtered = ""
        self.last_error = ""
        self.received = 0
        self.dropped = 0
        self._names: dict[str, dict[str, object]] = {}

    @property
    def name(self) -> str:
        return "luna"

    @property
    def connected(self) -> bool:
        return self._connected

    def set_known_speakers(self, names: Iterable[str]) -> None:
        """Sync the parser's registry-backed name set (case-insensitive)."""
        self.parser.set_known_names(names)

    def set_name_codes(self, value: object) -> None:
        """Update the game's ``actor_names`` placeholder mapping."""
        self.parser.set_name_codes(value)

    def set_url(self, url: str) -> None:
        """Point the adapter at another endpoint (takes effect on next start)."""
        self.url = (url or settings.luna_ws_url).strip()

    def start(self) -> None:
        if self._running:
            return
        if not self.url:
            log.warning("Luna adapter has no websocket URL - not started")
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="luna-adapter", daemon=True)
        self._thread.start()
        log.info("Luna adapter started (%s)", self.url)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._connected = False
        self.client_count = 0
        log.info("Luna adapter stopped")

    def is_running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def state(self) -> dict[str, object]:
        """Thread-safe snapshot for the GUI's Luna card."""
        with self._stats_lock:
            return {
                "running": self._running,
                "connected": self._connected,
                "url": self.url,
                "clients": self.client_count,
                "received": self.received,
                "dropped": self.dropped,
                "last_raw": self.last_raw,
                "last_line": dict(self.last_line) if self.last_line else None,
                "last_filtered": self.last_filtered,
                "last_error": self.last_error,
                "names": self._names_seen_locked(),
            }

    def names_seen(self) -> list[dict[str, object]]:
        """Speakers this stream has delivered, most frequent first."""
        with self._stats_lock:
            return self._names_seen_locked()

    def reset_stats(self) -> None:
        """Forget counters and seen names (called when a new game is loaded)."""
        with self._stats_lock:
            self.received = 0
            self.dropped = 0
            self.last_raw = ""
            self.last_line = None
            self.last_filtered = ""
            self.last_error = ""
            self._names.clear()

    def _names_seen_locked(self) -> list[dict[str, object]]:
        return [
            {"name": name, **record}
            for name, record in sorted(
                self._names.items(),
                key=lambda item: (-int(item[1]["count"]), item[0].casefold()),
            )
        ]

    def _note_filtered(self, reason: str, raw: str) -> None:
        with self._stats_lock:
            self.dropped += 1
            self.last_filtered = reason
        self.notify_filtered(reason, raw)

    def _note_line(self, dialogue: Dialogue) -> None:
        # One timestamp for both snapshots: the GUI shows them as the same
        # moment, and two time.time() calls always differ by a few microseconds.
        at = time.time()
        with self._stats_lock:
            self.last_line = {
                "speaker": dialogue.speaker,
                "text": dialogue.text,
                "at": at,
            }
            self.last_error = ""
            if dialogue.speaker:
                record = self._names.get(dialogue.speaker)
                if record is None:
                    record = {"count": 0, "last_seen": 0.0}
                    self._names[dialogue.speaker] = record
                record["count"] = int(record["count"]) + 1
                record["last_seen"] = at

    def _set_error(self, error: str) -> None:
        with self._stats_lock:
            self.last_error = error[:300]

    # ------------------------------------------------------------------
    # Connection loop
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        from websockets.sync.client import connect

        backoff = 1.0
        while self._running:
            try:
                with connect(self.url, open_timeout=5) as websocket:
                    self._connected = True
                    self.client_count = 1
                    backoff = 1.0
                    self._set_error("")
                    log.info("Luna websocket connected (%s)", self.url)
                    while self._running:
                        try:
                            message = websocket.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        self._handle_frame(message)
            except Exception as exc:
                self._connected = False
                self.client_count = 0
                if not self._running:
                    break
                self._set_error(str(exc) or exc.__class__.__name__)
                log.debug("Luna websocket unavailable (%s): %s", self.url, exc)
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
            finally:
                self._connected = False
                self.client_count = 0

    # ------------------------------------------------------------------
    # Frame handling
    # ------------------------------------------------------------------

    def _handle_frame(self, message: str | bytes) -> None:
        raw = message if isinstance(message, str) else message.decode("utf-8", errors="ignore")
        raw = raw.strip()
        if not raw:
            return
        with self._stats_lock:
            self.received += 1
            self.last_raw = raw[:400]
        if raw == self._last_raw:
            return
        self._last_raw = raw
        self._handle_text(raw)

    def _handle_text(self, raw: str) -> None:
        if is_renpy_exception(raw):
            self._note_filtered("renpy_exception", raw)
            return
        try:
            dialogue = self.parser.parse(raw, source=self.name)
        except Exception:
            log.exception("Luna parse error (swallowed)")
            self._note_filtered("parse_error", raw)
            return

        if not dialogue.is_voiceable:
            reason = "garbage" if has_hook_markup(raw) else "not_voiceable"
            self._note_filtered(reason, raw)
            return
        if len(dialogue.text) < settings.min_text_length:
            self._note_filtered("too_short", raw)
            return

        key = (dialogue.speaker, dialogue.text.casefold())
        if key == self._last_key:
            return
        self._last_key = key

        self._note_line(dialogue)
        log.debug("Luna -> %s: %s", dialogue.speaker, dialogue.text[:60])
        try:
            self.on_dialogue(dialogue)
        except Exception:
            log.exception("on_dialogue callback failed (swallowed)")

    def _handle_hook_text(self, raw: str) -> Dialogue | None:
        """Normalize one hook payload; exposed for tests and diagnostics."""
        dialogue = self.parser.parse(raw, source=self.name)
        return dialogue if dialogue.is_voiceable else None
