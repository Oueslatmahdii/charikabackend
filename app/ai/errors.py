"""Errors shared by the AI providers."""


class AIUnavailableError(Exception):
    """The AI service can't be reached or answered with an error.

    Temporary by nature (model loading, server restarting, network): callers
    retry (worker) or show "assistant unavailable, try again" (API).
    """
