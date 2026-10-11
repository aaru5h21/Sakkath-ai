"""Wake-word gating.

Keyword-based detection over the (already transcribed) utterance — honest and
deterministic. A neural wake word (Picovoice Porcupine etc.) can be dropped in
later by implementing :class:`WakeWordDetector` with the same interface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

@dataclass(slots=True)
class WakeResult:
    woke: bool                 # this utterance should be handled
    text: str                  # text with the wake word stripped
    was_triggered: bool        # wake word was actually present
    follow_up: bool = False    # handled because of an open conversation window


_PUNCT = re.compile(r"^[\s,.;:!?'\"“”]+|[\s,.;:!?'\"“”]+$")


class WakeWordDetector:
    def __init__(self, wake_words: list[str], enabled: bool = True) -> None:
        self.wake_words = [w.strip().lower() for w in wake_words if w.strip()]
        self.enabled = enabled

    def feed(self, text: str, conversation_open: bool = False) -> WakeResult:
        cleaned = _PUNCT.sub("", text).strip()
        lowered = cleaned.lower()

        if not self.enabled:
            return WakeResult(True, cleaned, False)

        for word in self.wake_words:
            if lowered == word:
                return WakeResult(True, "", True)
            if lowered.startswith(word) and (len(lowered) == len(word)
                                             or not lowered[len(word)].isalnum()):
                rest = cleaned[len(word):]
                return WakeResult(True, _PUNCT.sub("", rest).strip(), True)

        # No wake word: only accept as a follow-up inside an open conversation.
        if conversation_open and lowered:
            return WakeResult(True, cleaned, False, follow_up=True)

        return WakeResult(False, cleaned, False)
