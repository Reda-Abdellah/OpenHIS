"""What the SDK refuses in a token, whatever library reads it."""
import base64
import json
from unittest.mock import AsyncMock

import jwt
import pytest
from cryptography.hazmat.primitives import serialization

import harness


def _by_hand(header: dict, claims: dict, secret: bytes | None) -> str:
    """PyJWT refuses to sign with a public key: an attacker does not ask it."""
    import hashlib
    import hmac

    def part(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    signed = f"{part(json.dumps(header).encode())}.{part(json.dumps(claims).encode())}"
    signature = hmac.new(secret, signed.encode(), hashlib.sha256).digest() if secret else b""
    return f"{signed}.{part(signature)}"


def _public(encoding) -> bytes:
    return harness._SIGNING_KEY.public_key().public_bytes(
        encoding, serialization.PublicFormat.SubjectPublicKeyInfo)


GOOD = harness.make_token(["admin"])
CLAIMS = jwt.decode(GOOD, options={"verify_signature": False})
KID = {"typ": "JWT", "kid": harness.TEST_KID}

FORGED = {
    "no signature":              _by_hand({**KID, "alg": "none"}, CLAIMS, None),
    "public key as a password":  _by_hand({**KID, "alg": "HS256"}, CLAIMS, _public(serialization.Encoding.PEM)),
    "the same key in DER":       _by_hand({**KID, "alg": "HS256"}, CLAIMS, _public(serialization.Encoding.DER)),
    "another key, our key id":   harness.make_token(["admin"], _pem=harness._FOREIGN_PEM),
    "unknown key id":            harness.make_token(["admin"], _kid="other"),
    "for another application":   harness.make_token(["admin"], audience="account"),
    "for nobody":                jwt.encode({k: v for k, v in CLAIMS.items() if k != "aud"},
                                            harness._SIGNING_PEM, "RS256", {"kid": harness.TEST_KID}),
    "that never expires":        jwt.encode({k: v for k, v in CLAIMS.items() if k != "exp"},
                                            harness._SIGNING_PEM, "RS256", {"kid": harness.TEST_KID}),
}


@pytest.fixture
def validate(monkeypatch):
    import openhis_sdk.auth as auth
    # The encryption key of Keycloak is in its list too.
    keys = {"keys": [{**harness.TEST_JWKS["keys"][0], "kid": "enc", "use": "enc", "alg": "RSA-OAEP"},
                     *harness.TEST_JWKS["keys"]]}
    monkeypatch.setattr(auth, "_get_jwks", AsyncMock(return_value=keys))
    monkeypatch.setattr(auth, "KEYCLOAK_AUDIENCE", harness.TEST_AUDIENCE)
    return auth.validate_token


@pytest.mark.asyncio
async def test_a_good_token_is_read(validate):
    assert (await validate(GOOD))["roles"] == ["admin"]


@pytest.mark.parametrize("token", FORGED.values(), ids=FORGED)
@pytest.mark.asyncio
async def test_a_forged_token_is_refused(validate, token):
    with pytest.raises((jwt.PyJWTError, ValueError)):
        await validate(token)
