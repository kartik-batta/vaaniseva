"""Provider event interpretation, not authorization.

Google ADK treats the Gemini 3.x input_transcription event as final (interim
captions have a separate field). Scope the implicit completion rule to the
tested target model, require fresh audio, and reject ambiguous event sequences.
Explicit finished=False is never inferred to be final.
"""
from dataclasses import dataclass

SINGLE_FINAL_MODELS = {"gemini-3.8-live"}


@dataclass
class InputLifecycle:
    model: str
    audio_seen: bool = False
    fragment_seen: bool = False
    completed: bool = False
    invalid: bool = False

    def reset(self):
        self.audio_seen = self.fragment_seen = self.completed = self.invalid = False

    def audio(self):
        self.audio_seen = True

    def classify(self, text, finished):
        """Return partial/final/invalid; no implicit completion for unknown models."""
        if self.invalid or (self.completed and text.strip()):
            self.invalid = True
            return "invalid"
        if self.completed:
            return "ignore"
        if finished is True:
            self.completed = True
            return "final"
        if (finished is None and text.strip() and self.model in SINGLE_FINAL_MODELS
                and self.audio_seen and not self.fragment_seen):
            self.completed = True
            return "final"
        if text.strip():
            self.fragment_seen = True
        return "partial"


def interaction_done(content):
    # Legacy models omit interaction_status. Never treat a known intermediate
    # completion as idle. Model completion is NOT user input completion.
    status = getattr(content, "interaction_status", None)
    return bool(content.turn_complete and str(status).split(".")[-1] not in
                {"IN_PROGRESS", "INTERACTION_STATUS_UNSPECIFIED"})
