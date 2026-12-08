"""Authentication for result submissions.

Two independent schemes, either of which is enough to accept a result:

* OIDC: GitHub mints a short-lived RS256 token for the publishing workflow.  We
  check the signature against GitHub's JWKS and then pin three claims, so a
  token minted for any other repository or workflow cannot be replayed here.
* HMAC: a shared secret over ``<timestamp>.<body>`` with a small clock window.

Both are verified before the body is parsed, and neither grants any capability
beyond "append one match result".
"""

from __future__ import annotations

import hashlib
import hmac
import time

from jwt import PyJWKClient, PyJWTError
import jwt

GITHUB_JWKS_URL = "https://token.actions.githubusercontent.com/.well-known/jwks"
HMAC_MAX_SKEW_S = 300


class AuthError(Exception):
    """Raised when a submission cannot be authenticated."""


class GitHubOIDC:
    def __init__(
        self,
        audience: str,
        repository: str,
        workflow_prefix: str,
        jwks_url: str = GITHUB_JWKS_URL,
    ) -> None:
        self.audience = audience
        self.repository = repository
        self.workflow_prefix = workflow_prefix
        self._keys = PyJWKClient(jwks_url)

    def verify(self, token: str) -> dict:
        try:
            signing_key = self._keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self.audience,
                options={"require": ["exp", "iat", "aud"]},
            )
        except PyJWTError as exc:
            raise AuthError(f"oidc token rejected: {exc}") from exc

        if claims.get("repository") != self.repository:
            raise AuthError("oidc token is for a different repository")
        workflow_ref = claims.get("workflow_ref", "")
        if not workflow_ref.startswith(self.workflow_prefix):
            raise AuthError("oidc token is for a different workflow")
        return claims


def verify_hmac(headers: dict, body: bytes, secret: str) -> bool:
    timestamp = headers.get("x-arena-timestamp")
    signature = headers.get("x-arena-signature")
    if not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - sent_at) > HMAC_MAX_SKEW_S:
        return False
    message = f"{timestamp}.".encode("utf-8") + body
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def authenticate(headers: dict, body: bytes, oidc: GitHubOIDC | None, hmac_secret: str | None) -> str:
    """Return the scheme that authenticated the request, or raise AuthError."""
    authorization = headers.get("authorization", "")
    bearer = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    oidc_error: str | None = None

    if bearer and oidc is not None:
        try:
            claims = oidc.verify(bearer)
            return f"oidc:{claims.get('workflow_ref', '')}"
        except AuthError as exc:
            oidc_error = str(exc)

    if hmac_secret and verify_hmac(headers, body, hmac_secret):
        return "hmac"

    raise AuthError(oidc_error or "no valid credentials")
