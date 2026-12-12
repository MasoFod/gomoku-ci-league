import hashlib
import hmac
import time
import unittest

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from server.auth import (
    GITHUB_ISSUER,
    AuthError,
    GitHubOIDC,
    authenticate,
    verify_hmac,
)

REPOSITORY = "owner/league"
AUDIENCE = "gomoku-league"


class _StubKeys:
    """Stands in for PyJWKClient so no request leaves the test."""

    def __init__(self, key):
        self.key = key

    def get_signing_key_from_jwt(self, token):  # noqa: ARG002 - signature match
        return type("SigningKey", (), {"key": self.key})()


class OIDCTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.oidc = GitHubOIDC(AUDIENCE, REPOSITORY, f"{REPOSITORY}/.github/workflows/")
        self.oidc._keys = _StubKeys(self.private_key.public_key())

    def mint(self, **overrides):
        now = int(time.time())
        claims = {
            "iss": GITHUB_ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + 300,
            "repository": REPOSITORY,
            "workflow_ref": f"{REPOSITORY}/.github/workflows/arena.yml@refs/heads/main",
        }
        for key, value in overrides.items():
            if value is None:
                claims.pop(key, None)
            else:
                claims[key] = value
        return jwt.encode(claims, self.private_key, algorithm="RS256")

    def test_a_matching_token_is_accepted(self):
        claims = self.oidc.verify(self.mint())
        self.assertEqual(claims["repository"], REPOSITORY)

    def test_the_issuer_is_pinned(self):
        # Without this the JWKS URL is the only thing tying the key to GitHub.
        with self.assertRaises(AuthError):
            self.oidc.verify(self.mint(iss="https://example.invalid"))

    def test_a_token_without_an_issuer_is_refused(self):
        with self.assertRaises(AuthError):
            self.oidc.verify(self.mint(iss=None))

    def test_a_token_for_another_audience_is_refused(self):
        with self.assertRaises(AuthError):
            self.oidc.verify(self.mint(aud="something-else"))

    def test_a_token_for_another_repository_is_refused(self):
        with self.assertRaises(AuthError):
            self.oidc.verify(self.mint(repository="someone/else"))

    def test_a_token_for_another_workflow_is_refused(self):
        with self.assertRaises(AuthError):
            self.oidc.verify(
                self.mint(workflow_ref=f"{REPOSITORY}/.github/workflows/release.yml@main")
            )

    def test_only_the_reporting_workflows_are_allowed(self):
        for name in ("arena.yml", "publish.yml"):
            with self.subTest(name=name):
                ref = f"{REPOSITORY}/.github/workflows/{name}@refs/heads/main"
                self.assertEqual(self.oidc.verify(self.mint(workflow_ref=ref))["workflow_ref"], ref)

    def test_a_forged_signature_is_refused(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        forged = jwt.encode(
            {
                "iss": GITHUB_ISSUER,
                "aud": AUDIENCE,
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "repository": REPOSITORY,
                "workflow_ref": f"{REPOSITORY}/.github/workflows/arena.yml@main",
            },
            other,
            algorithm="RS256",
        )
        with self.assertRaises(AuthError):
            self.oidc.verify(forged)


class HMACTests(unittest.TestCase):
    SECRET = "s3cret"

    def sign(self, body, timestamp, secret=None):
        message = f"{timestamp}.".encode() + body
        return hmac.new((secret or self.SECRET).encode(), message, hashlib.sha256).hexdigest()

    def headers(self, body, timestamp=None, secret=None):
        stamp = timestamp or str(int(time.time()))
        return {"x-arena-timestamp": stamp, "x-arena-signature": self.sign(body, stamp, secret)}

    def test_a_fresh_signature_is_accepted(self):
        body = b'{"match_key": "m"}'
        self.assertTrue(verify_hmac(self.headers(body), body, self.SECRET))

    def test_a_tampered_body_is_refused(self):
        headers = self.headers(b"{}")
        self.assertFalse(verify_hmac(headers, b'{"x": 1}', self.SECRET))

    def test_a_stale_timestamp_is_refused(self):
        body = b"{}"
        self.assertFalse(
            verify_hmac(self.headers(body, str(int(time.time()) - 10_000)), body, self.SECRET)
        )

    def test_a_future_timestamp_is_refused(self):
        body = b"{}"
        self.assertFalse(
            verify_hmac(self.headers(body, str(int(time.time()) + 10_000)), body, self.SECRET)
        )

    def test_missing_headers_are_refused(self):
        self.assertFalse(verify_hmac({}, b"{}", self.SECRET))
        self.assertFalse(verify_hmac({"x-arena-timestamp": "1"}, b"{}", self.SECRET))

    def test_a_non_numeric_timestamp_is_refused(self):
        body = b"{}"
        headers = {"x-arena-timestamp": "soon", "x-arena-signature": "0" * 64}
        self.assertFalse(verify_hmac(headers, body, self.SECRET))

    def test_authenticate_prefers_oidc_and_falls_back_to_hmac(self):
        body = b"{}"
        headers = self.headers(body)
        self.assertEqual(authenticate(headers, body, None, self.SECRET), "hmac")
        self.assertEqual(
            authenticate({**headers, "authorization": "Bearer nonsense"}, body, None, self.SECRET),
            "hmac",
            "a broken bearer token must not stop the HMAC fallback",
        )

    def test_authenticate_refuses_when_nothing_matches(self):
        with self.assertRaises(AuthError):
            authenticate({}, b"{}", None, self.SECRET)
        with self.assertRaises(AuthError):
            authenticate({}, b"{}", None, None)


if __name__ == "__main__":
    unittest.main()
