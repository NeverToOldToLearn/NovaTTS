"""Name-candidate proposals backed by a small JSON file.

"Name: ..." prefixes that the strict parsers refused are kept here so they
survive a restart and keep showing on the Characters screen as linkable
suggestions. A candidate is never a speaker on its own: only an explicit
registration (the GUI's Link button, or the registry) moves a name into the
speaker registry. The store lives beside the game's ``speakers.json`` so
proposals belong to — and are deleted with — that game.

Invariants (mirrors the speaker registry):
- Mutations happen only through this class (lock-protected).
- The file is written atomically (tmp + replace).
- The entry cap evicts the least-seen proposal, so junk cannot pile up.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)


class NameCandidateStore:
    def __init__(
        self,
        file_path: str | Path,
        max_entries: int = 40,
        autosave_interval: float = 30.0,
    ) -> None:
        self.file_path = Path(file_path)
        self.max_entries = max_entries
        self.autosave_interval = autosave_interval

        self._entries: dict[str, dict[str, object]] = {}  # key: case-folded name
        self._lock = threading.Lock()
        self._dirty = False
        self._last_save = 0.0

        self._load()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def note(self, name: str) -> None:
        """Record one sighting of a candidate name (first spelling wins)."""
        name = name.strip()
        if not name:
            return
        key = name.casefold()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= self.max_entries:
                    # Full: make room by dropping the least-seen proposal.
                    rarest_key = min(self._entries, key=lambda k: int(self._entries[k]["count"]))  # type: ignore[arg-type]
                    del self._entries[rarest_key]
                self._entries[key] = {"name": name, "count": 1}
            else:
                entry["count"] = int(entry["count"]) + 1
            self._dirty = True

    def items(self) -> list[dict[str, object]]:
        """A copy of all proposals, as ``{"name": ..., "count": ...}`` dicts."""
        with self._lock:
            return [dict(entry) for entry in self._entries.values()]

    def save(self) -> None:
        """Persist to disk unconditionally (game switch / shutdown)."""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file_path.with_suffix(".json.tmp")
        # items() takes the lock itself: never call it while holding it
        # (the lock is not reentrant).
        payload = {"candidates": self.items()}
        tmp.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(self.file_path)
        with self._lock:
            self._dirty = False
            self._last_save = time.monotonic()
        log.debug("Name candidates saved to %s", self.file_path)

    def maybe_autosave(self) -> None:
        """Persist only when dirty and the interval has elapsed."""
        with self._lock:
            if not self._dirty:
                return
            if time.monotonic() - self._last_save < self.autosave_interval:
                return
            should_save = True
        if should_save:
            self.save()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if not self.file_path.exists():
            return
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
            raw = data.get("candidates", []) if isinstance(data, dict) else []
            entries: dict[str, dict[str, object]] = {}
            for item in raw:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                try:
                    count = int(item.get("count", 1))
                except (TypeError, ValueError):
                    count = 1
                entries[name.casefold()] = {"name": name, "count": max(count, 1)}
            self._entries = entries
            log.info("Loaded %d name candidates from %s", len(entries), self.file_path)
        except (json.JSONDecodeError, OSError) as exc:
            log.error("Failed to load name candidates: %s (starting empty)", exc)
            self._entries = {}