from typing import Annotated

from fastapi import Depends

from app.service.alerts.notifier import LogNotifier, Notifier

_notifier = LogNotifier()


def get_notifier() -> Notifier:
    """The notifier used by requests; tests replace it."""
    return _notifier


NotifierDep = Annotated[Notifier, Depends(get_notifier)]
