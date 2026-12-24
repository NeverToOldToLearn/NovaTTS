"""RenPy clipboard adapter.

Polls the system clipboard for Ren'Py ``copy_voice_to_clipboard`` output
(``Name: Text``) and forwards normalized dialogue to the callback. Some
builds copy the speaker and the line as two paragraphs (``Name\n\nText``);
that shape is normalized to the colon form before filtering (see
``_normalize_two_line``).

Gate order matters: the blacklist runs on the RAW clipboard string, before
the parser picks a speaker. A game that keeps its HUD visible pushes lines
like ``250 $: Rick: Hi``; filtering the raw line removes the HUD value and
leaves the real speaker, instead of handing the leftover to the narrator.

The exception is a raw line the parser can already resolve by itself: its
junk prefix is skipped segment by segment, so rewriting the text first is
both redundant and risky (deleting a digit from ``DAY 1:`` manufactures a
``DAY`` speaker). Those captures go to the parser untouched and the body
pass in ``main.on_dialogue`` still strips blacklisted words from the line.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterable

import pyperclip

from ..blacklist import Blacklist, is_renpy_exception
from ..config import settings
from ..parser.luna import LunaParser, has_hook_markup, is_plausible_character_name
from ..parser.renpy import RenPyParser
from .base import DialogueCallback, FilteredCallback, InputAdapter
from .rawclipboard import RawClipboardLogger

log = logging.getLogger(__name__)

# Some VN builds (and Luna's clipboard output) copy the speaker and the line
# as two paragraphs instead of one ``Name: Text`` line:
#     Gia
#
#     Now this is something I would put into my room.
_TWO_LINE_SPLIT = re.compile(r"\r?\n\s*\r?\n+")

# Ren'Py's clipboard accessibility mode copies *every* visible text displayable,
# so a game that shows a play-time clock in its say screen puts that clock on
# the clipboard right next to the dialogue (e.g. ``Playtime: 27m``). Left in,
# the word "Playtime" passes the speaker heuristics and steals the line, so the
# real dialogue on the next line never gets read. The value shapes mirror a
# Ren'Py game's ``format_play_time`` readout: ``<1m`` (no closing bracket!),
# ``27m`` and ``1h 05m``.
_PLAYTIME_CLOCK = re.compile(
    r"\bPlaytime\s*:\s*(?:<\s*\d+\s*m\s*>?|\d+\s*h\s*\d+\s*m|\d+\s*m)",
    re.IGNORECASE,
)


class ClipboardAdapter(InputAdapter):
    """Poll-based adapter for the RenPy clipboard pipeline."""

    def __init__(self, on_dialogue: DialogueCallback, blacklist: Blacklist | None = None, on_filtered: FilteredCallback | None = None) -> None:
        super().__init__(on_dialogue, on_filtered)
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_clipboard: str = ""
        self.parser = RenPyParser()
        # LunaTranslator can also copy its hook output to the clipboard (it
        # does by default); those lines carry inline game markup that the
        # RenPy parser would garble, so they get their own parser.
        self.luna_parser = LunaParser(name_codes=settings.actor_names)
        self.blacklist = blacklist
        self.raw_log = RawClipboardLogger(
            settings.clipboard_raw_log,
            enabled=settings.log_raw_clipboard,
        )

    @property
    def name(self) -> str:
        return "clipboard"

    def set_known_speakers(self, names: Iterable[str]) -> None:
        """Sync the parser's registry-backed name set (case-insensitive)."""
        self.parser.set_known_names(names)
        self.luna_parser.set_known_names(names)

    def set_name_codes(self, value: object) -> None:
        """Update the game's ``actor_names`` placeholder mapping."""
        self.luna_parser.set_name_codes(value)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="clipboard-adapter", daemon=True)
        self._thread.start()
        log.info("Clipboard adapter started (poll %.2fs)", settings.poll_interval)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        log.info("Clipboard adapter stopped")

    def is_running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        while self._running:
            try:
                self._tick()
            except Exception:
                log.exception("Clipboard poll error (swallowed)")
            time.sleep(settings.poll_interval)

    def _tick(self) -> None:
            current = pyperclip.paste().strip()
            if not current or current == self._last_clipboard:
                return
            self._last_clipboard = current
            # Raw capture logged before ANY preprocessing so the exact source
            # text is available for regex/filter tuning.
            if is_renpy_exception(current):
                self.raw_log.log_entry(current, "BLOCKED:renpy_exception")
                log.debug("Skipping RenPy exception dump: %r", current[:80])
                self.notify_filtered("renpy_exception", current)
                return

            if len(current) < settings.min_text_length:
                self.raw_log.log_entry(current, "BLOCKED:too_short")
                return
            if self._is_garbage(current):
                self.raw_log.log_entry(current, "BLOCKED:garbage")
                log.debug("Skipping non-dialogue clipboard: %r", current[:60])
                self.notify_filtered("garbage", current)
                return

            # A Luna/Textractor hook payload is not a "Name: text" line: run
            # it through the hook parser before the blacklist rewrites (and
            # garbles) the markup. The body pass in main still applies the
            # blacklist to the extracted dialogue.
            if has_hook_markup(current):
                self._handle_hook_payload(current)
                return

            # Keep the exact source text for the diagnostic log, but drop a
            # Ren'Py play-time HUD clock first, then resolve the "Name\n\nText"
            # shape before the blacklist flattens it into narration (see
            # _strip_playtime_clock and _normalize_two_line).
            capture = current
            current = self._strip_playtime_clock(current)
            current = self._normalize_two_line(current)

            # Blacklist BEFORE parsing: the whole raw line is filtered, so
            # UI junk in front of a real speaker is removed and only the
            # dialogue is left to pick a voice from. A registered speaker
            # name is protected so a blacklisted word that happens to be a
            # character name cannot swallow it.
            raw = current
            current = self._apply_blacklist(raw)
            if not current:
                return

            dialogue = self.parser.parse(current, source=self.name)
            # When a blacklisted label was stripped, the remainder can be a
            # nested "Name: ..." chain the strict RenPy parser won't unwrap;
            # fall back to the more permissive hook parser so the real speaker
            # (e.g. "Zenda") can be found.
            if dialogue.speaker is None and current != raw:
                try:
                    alt = self.luna_parser.parse(current, source=self.name)
                    if alt.speaker or alt.text != dialogue.text:
                        dialogue = alt
                except Exception:
                    pass
            if not dialogue.is_voiceable:
                # Speaker-only line ("Zenda:") — forward so the speaker is registered.
                if dialogue.speaker:
                    self.raw_log.log_entry(capture, "OK:speaker_only")
                    try:
                        self.on_dialogue(dialogue)
                    except Exception:
                        log.exception("on_dialogue callback failed (swallowed)")
                    return
                self.raw_log.log_entry(capture, "BLOCKED:not_voiceable")
                return
            self.raw_log.log_entry(capture, "OK" if current == raw else f"OK:filtered -> {current[:80]}")
            log.debug("Clipboard -> %s: %s", dialogue.speaker, dialogue.text[:60])
            try:
                self.on_dialogue(dialogue)
            except Exception:
                log.exception("on_dialogue callback failed (swallowed)")

    def _handle_hook_payload(self, raw: str) -> None:
        """Parse a Luna/Textractor hook line that reached the clipboard."""
        try:
            dialogue = self.luna_parser.parse(raw, source=self.name)
            valid = (dialogue.is_voiceable and len(dialogue.text) >= settings.min_text_length) or bool(dialogue.speaker)
        except Exception:
            log.exception("Luna clipboard parse failed (swallowed)")
            dialogue, valid = None, False
        if dialogue is None or not valid:
            self.raw_log.log_entry(raw, "BLOCKED:garbage")
            log.debug("Skipping unusable hook clipboard: %r", raw[:60])
            self.notify_filtered("garbage", raw)
            return
        self.raw_log.log_entry(raw, "OK:hook")
        log.debug("Clipboard hook -> %s: %s", dialogue.speaker, dialogue.text[:60])
        try:
            self.on_dialogue(dialogue)
        except Exception:
            log.exception("on_dialogue callback failed (swallowed)")

    @staticmethod
    def _strip_playtime_clock(text: str) -> str:
        """Remove a Ren'Py play-time HUD clock readout like ``Playtime: 27m``.

        The clipboard accessibility mode copies every visible text displayable,
        so a say screen that shows a play-time clock puts it on the clipboard
        beside the dialogue. Removing it here (before the two-line reshape and
        the blacklist) leaves only the dialogue to parse; otherwise "Playtime"
        passes the speaker heuristics and swallows the real line. Text without
        a clock readout is returned untouched, and the whole pass can be
        switched off with ``strip_renpy_accessibility``.
        """
        if not settings.strip_renpy_accessibility:
            return text
        cleaned, hits = _PLAYTIME_CLOCK.subn(" ", text)
        if not hits:
            return text
        return re.sub(r"\s+", " ", cleaned).strip()

    @staticmethod
    def _normalize_two_line(text: str) -> str:
        """Turn ``Name\\n\\nDialogue`` (or the reversed order) into ``Name: Dialogue``.

        The blacklist collapses whitespace, so if the paragraph break is not
        resolved first the RenPy parser sees plain narration: the name is
        then spoken out loud by the narrator and never registered as a
        speaker. Recognise the shape while the break is still visible and
        hand the parser its usual colon form.
        """
        parts = [part.strip() for part in _TWO_LINE_SPLIT.split(text.strip()) if part.strip()]
        if len(parts) != 2:
            return text
        first, second = parts
        # rstrip(".") lets the shared name check reject sentence fragments
        # like "No." / "Yes." (their bare words are stopwords) while real
        # names with an initial ("Mr. Smith") still qualify.
        first_is_name = is_plausible_character_name(first.rstrip("."))
        second_is_name = is_plausible_character_name(second.rstrip("."))
        if first_is_name and not second_is_name:
            return f"{first}: {second}"
        if second_is_name and not first_is_name:
            return f"{second}: {first}"
        return text

    def _speaker_is_blacklisted(self, name: str | None) -> bool:
        if not name or self.blacklist is None:
            return False
        try:
            return not self.blacklist.filter_text(name, preserve_prefix=False).strip()
        except Exception:
            return False

    def _strip_blacklisted_speaker_prefix(self, text: str) -> str:
        """Surgically remove a leading blacklisted speaker label.

        Unlike the full blacklist pass this preserves the rest of the line's
        structure (including colons) so the real speaker can still be parsed.
        """
        m = re.match(r"^\s*([^:]{1,40})\s*:\s*(\S.*)$", text)
        if not m:
            return text
        name = m.group(1).strip()
        if not self._speaker_is_blacklisted(name):
            return text
        rest = m.group(2).strip()
        # Strip leading HUD / counter junk glued in front of the real speaker,
        # e.g. "Playtime: 27m Rick: Sorry." -> "27m Rick: Sorry." -> "Rick: Sorry."
        rest = re.sub(r"^\d+(?:\.\d+)?\s*[mMhHsSdDkK]?\s*", "", rest)
        return rest

    def _parse_best(self, text: str):
        """Parse with RenPy rules, falling back to the more permissive Luna parser."""
        try:
            d = self.parser.parse(text, source=self.name)
        except Exception:
            d = None
        if d is not None and d.speaker:
            return d
        try:
            d2 = self.luna_parser.parse(text, source=self.name)
        except Exception:
            d2 = None
        if d2 is not None and d2.speaker:
            return d2
        return d if d is not None else d2

    def _apply_blacklist(self, raw: str) -> str:
        """Blacklist a raw capture, returning the text to parse ("" = drop)."""
        if self.blacklist is None:
            return raw
        # A line the parser can already resolve needs no raw rewrite: the
        # junk prefix is skipped segment by segment, so the spoken body is
        # already clean and the body pass (main.on_dialogue) still filters
        # blacklisted words out of it. Rewriting first is not just redundant
        # but harmful: deleting a digit turns ``DAY 1:`` into ``DAY :``, which
        # suddenly passes as a speaker and swallows the real line.
        # Exception: when the resolved speaker name itself is blacklisted (a
        # mod/UI label), strip that label surgically so structure is kept.
        try:
            parsed = self._parse_best(raw)
            if parsed and parsed.speaker is not None:
                if not self._speaker_is_blacklisted(parsed.speaker):
                    return raw
                # Peel blacklisted speaker prefixes, preserving line structure.
                stripped = raw
                for _ in range(4):
                    nxt = self._strip_blacklisted_speaker_prefix(stripped)
                    if nxt == stripped:
                        break
                    stripped = nxt
                    try:
                        p2 = self._parse_best(stripped)
                    except Exception:
                        break
                    if p2 is None or p2.speaker is None or not self._speaker_is_blacklisted(p2.speaker):
                        break
                return stripped
        except Exception:
            log.exception("Blacklist pre-parse failed (swallowed)")
        try:
            preserve = self.parser.has_known_speaker_prefix(raw)
            filtered = self.blacklist.filter_text(raw, preserve_prefix=preserve)
        except Exception:
            log.exception("Blacklist pass failed (swallowed)")
            return raw
        if not filtered:
            self.raw_log.log_entry(raw, "BLOCKED:blacklist")
            log.debug("Blacklisted clipboard line: %r", raw[:80])
            self.notify_filtered("blacklist", raw)
        return filtered

    @staticmethod
    def _is_garbage(text: str) -> bool:
        """Reject obvious non-dialogue noise; RenPy dumps handled above."""
        lowered = text.lower()
        return (
            "traceback" in lowered
            or "exception" in lowered
            or text.startswith(("Traceback", "  File ", "RuntimeError"))
        )
