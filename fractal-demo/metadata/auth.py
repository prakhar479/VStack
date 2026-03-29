import hmac
import os

from fastapi import Header, HTTPException, status


def require_token(x_fractal_token: str | None = Header(default=None)) -> None:
    """Validate shared PoC token for inter-service calls."""
    expected = os.getenv("FRACTAL_TOKEN", "")
    if not expected:
        # Token validation is disabled when no token is configured.
        return
    if not x_fractal_token or not hmac.compare_digest(x_fractal_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "unauthorized", "detail": "invalid_or_missing_fractal_token"},
        )
