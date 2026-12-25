from datetime import datetime


class LlmError(Exception):
    """Base class. The message is safe to show to a user."""


class LlmUnavailable(LlmError):
    """The API did not answer (429, 5xx, timeout). Not the model's fault: a benchmark question stays pending."""


class QuotaExhausted(LlmUnavailable):
    def __init__(self, model: str, resets_at: datetime):
        super().__init__(f"The daily quota of {model} is used up. It resets at {resets_at:%d %b %Y, %H:%M}.")
        self.resets_at = resets_at


class LlmRequestError(LlmError):
    """The API refused the request (bad key, unknown model, bad parameters). Retrying cannot help."""


class InvalidReply(LlmError):
    """The model did not return valid JSON, even after one retry."""

    def __init__(self, message: str, replies: list):
        super().__init__(message)
        self.replies = replies
