from __future__ import annotations

from collections.abc import Callable


class Stage4StopRequested(RuntimeError):
    """Raised when stage4 should stop at a safe checkpoint."""


StopChecker = Callable[[], bool] | None


def raise_if_stop_requested(should_stop: StopChecker, *, location: str = "") -> None:
    if should_stop is None or not should_stop():
        return
    message = "stage4 stop requested"
    if location:
        message = f"{message} at {location}"
    raise Stage4StopRequested(message)
