from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings

SettingsDep = Annotated[Settings, Depends(get_settings)]


def require_admin_key(
    settings: SettingsDep,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    """Protect write endpoints with the DEMO_ADMIN_KEY shared secret.

    When DEMO_ADMIN_KEY is empty the check is skipped so local development and
    the original docker-compose workflow keep working without extra setup.
    """
    expected = settings.admin_key
    if expected is None:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid X-API-Key header.",
            headers={"WWW-Authenticate": "X-API-Key"},
        )
