from functools import cache
from typing import Annotated

from fastapi import Depends

from app.config.settings import settings
from app.service.alerts.notifier import Notifier, build_notifier


@cache
def get_notifier() -> Notifier:
    """The notifier used by requests (built once); tests replace it."""
    return build_notifier(settings)


NotifierDep = Annotated[Notifier, Depends(get_notifier)]
