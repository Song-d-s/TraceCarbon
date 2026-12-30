"""Optional bearer-token authentication for the TraceCarbon HTTP API.

Authentication is opt-in. When ``TRACECARBON_API_TOKEN`` (or the ``api_token`` argument
of ``create_app``) is unset or empty, the API behaves exactly as before. When a token is
configured, every request under ``/api/`` and ``/v1/`` must carry
``Authorization: Bearer <token>``; comparison is constant-time.

The token is a single shared secret. It is not a user system, has no roles or audit trail
and is meant for protecting a local/trusted-network deployment or as a second layer in
front of a reverse proxy. See docs/SECURITY.md.
"""

from __future__ import annotations

import hmac
import os

TOKEN_ENV_VAR = "TRACECARBON_API_TOKEN"
MIN_TOKEN_LENGTH = 16
TOKEN_HELP = (
    f"{TOKEN_ENV_VAR} must be a single printable ASCII token without whitespace, "
    f"at least {MIN_TOKEN_LENGTH} characters long (generate one with "
    '`python -c "import secrets; print(secrets.token_urlsafe(32))"`), '
    "or unset/empty to disable authentication"
)


class AuthConfigurationError(ValueError):
    """Raised when the optional API token is configured unsafely."""


def resolve_api_token(value: str | None = None) -> str | None:
    """Return the configured token, or ``None`` when authentication is disabled.

    ``value`` (the explicit ``api_token`` argument) takes precedence over the environment
    variable when it is not ``None``. An unset variable or an empty string disables auth;
    a malformed or too-short value raises :class:`AuthConfigurationError` instead of
    silently starting a server with a token that cannot be sent or is trivially guessed.
    """

    raw = os.environ.get(TOKEN_ENV_VAR) if value is None else value
    if raw is None or raw == "":
        return None
    if any(not (0x21 <= ord(char) <= 0x7E) for char in raw):
        raise AuthConfigurationError(TOKEN_HELP)
    if len(raw) < MIN_TOKEN_LENGTH:
        raise AuthConfigurationError(TOKEN_HELP)
    return raw


def bearer_credential(header_value: str | None) -> str | None:
    """Extract the credential from an ``Authorization: Bearer ...`` header value.

    The scheme is matched case-insensitively. Anything else (missing header, another
    scheme, no credential, or an embedded newline) returns ``None``.
    """

    if not header_value or "\n" in header_value or "\r" in header_value:
        return None
    parts = header_value.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    credential = parts[1].strip()
    return credential or None


def token_matches(provided: str | None, expected: str) -> bool:
    """Compare a presented credential with the configured token in constant time."""

    if provided is None:
        return False
    # Comparing UTF-8 bytes with hmac.compare_digest keeps the comparison time independent
    # of where the first differing byte is.  The token itself is validated as printable
    # ASCII; headers are decoded by the server before they reach this function.
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
