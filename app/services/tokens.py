"""Short-lived ES256 JWTs (section 4.1).

- deploy token (audience "ct-deploy"): returned with an allowed gate request.
- switch token (audience "ct-traffic"): returned once a production release may
  switch traffic. A token of one kind is never accepted as the other.

LocalKeySigner uses a PEM key file, or an in-memory key when none is set (tests,
local dev). In GCP this becomes an IAM signJwt signer with no stored key.
"""

import hashlib
from datetime import timedelta
from functools import lru_cache
from typing import Any, Protocol

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import get_settings
from app.services.common import now

DEPLOY = "ct-deploy"
TRAFFIC = "ct-traffic"


class TokenSigner(Protocol):
    def sign(self, claims: dict[str, Any], audience: str = DEPLOY) -> str: ...
    def verify(
        self, token: str, leeway_seconds: int = 0, audience: str = DEPLOY
    ) -> dict[str, Any]: ...


class LocalKeySigner:
    def __init__(self, key_path: str = "") -> None:
        if key_path:
            with open(key_path, "rb") as fh:
                self._key = serialization.load_pem_private_key(fh.read(), password=None)
        else:
            self._key = ec.generate_private_key(ec.SECP256R1())
        self._public = self._key.public_key()
        self._issuer = get_settings().public_url

    def sign(self, claims: dict[str, Any], audience: str = DEPLOY) -> str:
        return jwt.encode(
            {"iss": self._issuer, "aud": audience, **claims}, self._key, algorithm="ES256"
        )

    def verify(self, token: str, leeway_seconds: int = 0, audience: str = DEPLOY) -> dict[str, Any]:
        return jwt.decode(
            token,
            self._public,
            algorithms=["ES256"],
            audience=audience,
            issuer=self._issuer,
            leeway=timedelta(seconds=leeway_seconds),
        )


@lru_cache
def get_signer() -> TokenSigner:
    return LocalKeySigner(get_settings().token_signing_key_path)


def mint(claims: dict[str, Any], ttl_seconds: int, audience: str = DEPLOY) -> tuple[str, Any]:
    issued = now()
    expires = issued + timedelta(seconds=ttl_seconds)
    token = get_signer().sign(
        {
            **claims,
            "iat": int(issued.timestamp()),
            "nbf": int(issued.timestamp()),
            "exp": int(expires.timestamp()),
        },
        audience,
    )
    return token, expires


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
