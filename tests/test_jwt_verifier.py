"""JWT verification tests. Uses real keys and signatures (PyJWT + cryptography) against a
fake JWKS fetcher and a fake clock; no network. Async tests run under pytest-asyncio
(asyncio_mode=auto)."""

import asyncio
import base64
import hashlib
import hmac
import json
import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.jwt_verifier import JWTVerifier
from app.errors import AuthUnavailableError, ForbiddenError, InvalidTokenError, TokenExpiredError

ISS = "https://proj.supabase.co/auth/v1"
AUD = "authenticated"
SUB = "c3a2f6a0-1d46-4a8d-8f0a-5b7f7b1d2a90"
DROP = object()


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def int_b64u(value: int, length: int) -> str:
    return b64u(value.to_bytes(length, "big"))


def ec_keypair(kid: str):
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": int_b64u(numbers.x, 32), "y": int_b64u(numbers.y, 32),
           "kid": kid, "use": "sig", "alg": "ES256"}
    return private, jwk


def rsa_keypair(kid: str):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private.public_key().public_numbers()
    jwk = {"kty": "RSA", "n": int_b64u(numbers.n, 256), "e": int_b64u(numbers.e, 3),
           "kid": kid, "use": "sig", "alg": "RS256"}
    return private, jwk


def claims(**overrides):
    now = int(time.time())
    base = {"iss": ISS, "aud": AUD, "sub": SUB, "role": "authenticated", "email": "student@example.edu",
            "exp": now + 3600, "iat": now}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not DROP}


def sign(private, payload, alg="ES256", kid="k1"):
    return jwt.encode(payload, private, algorithm=alg, headers={"kid": kid})


class FakeJwks:
    def __init__(self, *jwks):
        self.document = {"keys": list(jwks)}
        self.calls = 0
        self.fail = False

    async def __call__(self):
        self.calls += 1
        if self.fail:
            raise ConnectionError("jwks down")
        return self.document


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_verifier(fake, clock=None, **kwargs):
    params = dict(issuer=ISS, audience=AUD, allowed_algorithms=("ES256", "RS256"), fetch_jwks=fake,
                  clock=clock or FakeClock(), cache_ttl_seconds=600, min_refresh_interval_seconds=30)
    params.update(kwargs)
    return JWTVerifier(**params)


async def expect(coro, exc_type, code):
    try:
        await coro
    except exc_type as exc:
        assert exc.code == code, (exc.code, code)
        return exc
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"expected {exc_type.__name__}, nothing was raised")


# ----------------------------------------------------------------------- happy paths

async def test_valid_es256_token():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    payload = claims()
    user = await verifier.verify(sign(private, payload))
    assert user.id == SUB and user.email == "student@example.edu" and user.role == "authenticated"
    assert user.expires_at.timestamp() == payload["exp"] and user.expires_at.tzinfo is not None


async def test_valid_rs256_token_and_missing_email():
    private, jwk = rsa_keypair("r1")
    verifier = make_verifier(FakeJwks(jwk))
    user = await verifier.verify(sign(private, claims(email=DROP), alg="RS256", kid="r1"))
    assert user.email is None


async def test_hs256_only_when_allowed_with_secret():
    secret = "s" * 40
    fake = FakeJwks()
    token = jwt.encode(claims(), secret, algorithm="HS256")
    verifier = make_verifier(fake, allowed_algorithms=("ES256", "HS256"), hs_secret=secret)
    assert (await verifier.verify(token)).id == SUB
    assert fake.calls == 0  # symmetric tokens never touch the JWKS
    wrong = make_verifier(fake, allowed_algorithms=("ES256", "HS256"), hs_secret="t" * 40)
    await expect(wrong.verify(token), InvalidTokenError, "invalid_token")


# ----------------------------------------------------------------------- claim failures

async def test_expired_token():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    await expect(verifier.verify(sign(private, claims(exp=int(time.time()) - 3600))), TokenExpiredError, "token_expired")


async def test_bad_claims_are_rejected():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    now = int(time.time())
    bad = [
        claims(aud="other"), claims(aud=DROP), claims(iss="https://evil.example/auth/v1"), claims(iss=DROP),
        claims(sub=DROP), claims(sub="not-a-uuid"), claims(sub=12345), claims(exp=DROP),
        claims(role="anon"), claims(role=DROP), claims(role="service_role"), claims(nbf=now + 3600),
    ]
    for payload in bad:
        await expect(verifier.verify(sign(private, payload)), InvalidTokenError, "invalid_token")


async def test_anonymous_user_is_forbidden():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    await expect(verifier.verify(sign(private, claims(is_anonymous=True))), ForbiddenError, "forbidden")
    assert (await verifier.verify(sign(private, claims(is_anonymous=False)))).id == SUB


# ----------------------------------------------------------------------- signature / algorithm attacks

async def test_wrong_signing_key_same_kid():
    _legit, jwk = ec_keypair("k1")
    attacker, _ = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    await expect(verifier.verify(sign(attacker, claims())), InvalidTokenError, "invalid_token")


async def test_tampered_payload():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    header, payload, signature = sign(private, claims()).split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=="))
    forged["sub"] = "00000000-0000-4000-8000-000000000000"
    token = ".".join([header, b64u(json.dumps(forged).encode()), signature])
    await expect(verifier.verify(token), InvalidTokenError, "invalid_token")


async def test_alg_none_is_rejected():
    _private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    header = b64u(json.dumps({"alg": "none", "typ": "JWT", "kid": "k1"}).encode())
    payload = b64u(json.dumps(claims()).encode())
    await expect(verifier.verify(f"{header}.{payload}."), InvalidTokenError, "invalid_token")


def forge_hs256(payload, key_bytes, kid="k1"):
    header = b64u(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode())
    body = b64u(json.dumps(payload).encode())
    signature = hmac.new(key_bytes, f"{header}.{body}".encode(), hashlib.sha256).digest()
    return f"{header}.{body}.{b64u(signature)}"


async def test_algorithm_confusion_with_public_key_as_hmac_secret():
    private, jwk = ec_keypair("k1")
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    token = forge_hs256(claims(), public_pem)
    # HS256 not allowed: rejected by the allowlist.
    await expect(make_verifier(FakeJwks(jwk)).verify(token), InvalidTokenError, "invalid_token")
    # HS256 allowed with a real secret: forged signature still fails.
    allowed = make_verifier(FakeJwks(jwk), allowed_algorithms=("ES256", "HS256"), hs_secret="s" * 40)
    await expect(allowed.verify(token), InvalidTokenError, "invalid_token")


async def test_key_type_must_match_algorithm():
    _ec_private, ec_jwk = ec_keypair("k1")
    rsa_private, _ = rsa_keypair("k1")
    verifier = make_verifier(FakeJwks(ec_jwk))
    # Token claims RS256 for a kid that is an EC (ES256-only) key.
    await expect(verifier.verify(sign(rsa_private, claims(), alg="RS256", kid="k1")), InvalidTokenError, "invalid_token")


async def test_asymmetric_token_requires_kid():
    private, jwk = ec_keypair("k1")
    verifier = make_verifier(FakeJwks(jwk))
    await expect(verifier.verify(jwt.encode(claims(), private, algorithm="ES256")), InvalidTokenError, "invalid_token")


async def test_malformed_tokens():
    verifier = make_verifier(FakeJwks(ec_keypair("k1")[1]))
    for token in ["", "abc", "a.b", "a.b.c.d", "a.b.c", "x" * 9000, "..", None, 123]:
        await expect(verifier.verify(token), InvalidTokenError, "invalid_token")


def test_constructor_refuses_unsafe_configuration():
    async def fetch():
        return {}

    for kwargs in [
        dict(allowed_algorithms=()),
        dict(allowed_algorithms=("none",)),
        dict(allowed_algorithms=("ES256", "NONE")),
        dict(allowed_algorithms=("HS256",)),
    ]:
        try:
            JWTVerifier(issuer=ISS, audience=AUD, fetch_jwks=fetch, **kwargs)
        except ValueError:
            continue
        raise AssertionError(f"accepted unsafe config {kwargs}")


# ----------------------------------------------------------------------- JWKS cache behaviour

async def test_jwks_is_cached():
    private, jwk = ec_keypair("k1")
    fake = FakeJwks(jwk)
    verifier = make_verifier(fake)
    for _ in range(5):
        await verifier.verify(sign(private, claims()))
    assert fake.calls == 1


async def test_unknown_kid_does_not_hammer_jwks():
    private, jwk = ec_keypair("k1")
    other, _ = ec_keypair("ghost")
    fake, clock = FakeJwks(jwk), FakeClock()
    verifier = make_verifier(fake, clock)
    junk = sign(other, claims(), kid="ghost")
    await expect(verifier.verify(junk), InvalidTokenError, "invalid_token")
    await expect(verifier.verify(junk), InvalidTokenError, "invalid_token")
    await expect(verifier.verify(junk), InvalidTokenError, "invalid_token")
    assert fake.calls == 1
    clock.now += 31
    await expect(verifier.verify(junk), InvalidTokenError, "invalid_token")
    assert fake.calls == 2


async def test_key_rotation_picks_up_new_key_and_drops_old_one():
    old_private, old_jwk = ec_keypair("k1")
    new_private, new_jwk = ec_keypair("k2")
    fake, clock = FakeJwks(old_jwk), FakeClock()
    verifier = make_verifier(fake, clock)
    await verifier.verify(sign(old_private, claims()))

    fake.document = {"keys": [new_jwk]}
    new_token = sign(new_private, claims(), kid="k2")
    await expect(verifier.verify(new_token), InvalidTokenError, "invalid_token")  # throttled, still cached
    clock.now += 31
    assert (await verifier.verify(new_token)).id == SUB
    clock.now += 31
    await expect(verifier.verify(sign(old_private, claims())), InvalidTokenError, "invalid_token")


async def test_jwks_unavailable_without_cache():
    _private, jwk = ec_keypair("k1")
    fake = FakeJwks(jwk)
    fake.fail = True
    verifier = make_verifier(fake)
    private, _ = ec_keypair("k1")
    await expect(verifier.verify(sign(private, claims())), AuthUnavailableError, "auth_unavailable")


async def test_stale_keys_used_during_outage_but_only_for_a_bounded_time():
    private, jwk = ec_keypair("k1")
    fake, clock = FakeJwks(jwk), FakeClock()
    verifier = make_verifier(fake, clock)
    await verifier.verify(sign(private, claims()))

    fake.fail = True
    clock.now += 601  # past the TTL, refresh fails, cached key still used
    assert (await verifier.verify(sign(private, claims()))).id == SUB
    assert fake.calls == 2

    clock.now += 90_000  # beyond TTL + max stale window
    await expect(verifier.verify(sign(private, claims())), AuthUnavailableError, "auth_unavailable")


async def test_garbage_jwks_documents_are_ignored():
    private, jwk = ec_keypair("k1")
    fake = FakeJwks(jwk)
    fake.document = {"keys": [{"kty": "oct", "kid": "x", "k": "abc"}, "nope", {"kty": "EC"}]}
    verifier = make_verifier(fake)
    await expect(verifier.verify(sign(private, claims())), AuthUnavailableError, "auth_unavailable")


async def test_concurrent_requests_share_one_refresh():
    private, jwk = ec_keypair("k1")
    fake = FakeJwks(jwk)
    verifier = make_verifier(fake)
    users = await asyncio.gather(*[verifier.verify(sign(private, claims())) for _ in range(10)])
    assert all(u.id == SUB for u in users)
    assert fake.calls == 1
