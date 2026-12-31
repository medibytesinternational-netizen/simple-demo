"""Errors whose message was written for the person using the app (AUD-21).

A plain ValueError can come from anywhere, including a library or a parsing mistake, and its text can carry
internal detail. Only this subclass is shown to the user as written; any other ValueError gets a fixed message
and is logged by class name only (see main.py)."""


GENERIC_ERROR = "The request could not be processed. Check what was entered and try again."


class UserFacingError(ValueError):
    """The message is meant to be read by the user: what is wrong and what to do."""
