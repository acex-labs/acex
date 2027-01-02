import base64
import hashlib
import hmac
import json
import time

import pytest
from acex.ssh_sessions import SshSessionError
from acex.ssh_sessions import key_step as key_step_module
from acex.ssh_sessions.key_step import KeyStep
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from jose import jwk, jwt
from test_ssh_sessions import (
    KEY_CLIENT,
    KEY_ISSUER,
    KEY_SET,
    PERSON,
    KeyLogin,
    configured,
    key_login_provider,
    key_token,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def step(login=None, **changes) -> KeyStep:
    return KeyStep(configured(**changes), (login or KeyLogin()).transport())


def ec_provider(kid: str):
    """An EC P-256 key as an identity provider that signs with ES256 has it: the PEM to sign with and its JWK."""
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem, {**jwk.construct(public.decode(), "ES256").to_dict(), "kid": kid, "use": "sig"}


def es256_token(pem: str, kid: str) -> str:
    now = time.time()
    claims = {
        "iss": KEY_ISSUER,
        "aud": KEY_CLIENT,
        "azp": KEY_CLIENT,
        "iat": now,
        "exp": now + 300,
        "auth_time": now - 20,
        "email": "alice@example.org",
        "email_verified": True,
    }
    return jwt.encode(claims, pem, algorithm="ES256", headers={"kid": kid})


def b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class TestTheAlgorithms:
    async def test_refuses_a_header_that_names_an_algorithm_the_library_does_not_have(self):
        forged = f"{b64({'alg': 'PS256', 'typ': 'JWT'})}.{b64({'iss': KEY_ISSUER})}.AAAA"
        with pytest.raises(SshSessionError) as raised:
            await step().verify(forged, PERSON)
        assert raised.value.status == 401
        assert "PS256" not in key_step_module.ALGORITHMS

    @pytest.mark.parametrize("alg", ["none", "HS256", "HS384", "HS512"])
    async def test_refuses_no_signature_and_shared_secret_algorithms(self, alg):
        public_pem = jwk.construct(KEY_SET["keys"][0], "RS256").to_pem()
        header, payload = b64({"alg": alg, "typ": "JWT"}), b64({"iss": KEY_ISSUER, "aud": KEY_CLIENT})
        if alg == "none":
            token = f"{header}.{payload}."
        else:
            digest = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}[alg]
            signature = hmac.new(public_pem, f"{header}.{payload}".encode(), digest).digest()
            token = f"{header}.{payload}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"
        with pytest.raises(SshSessionError) as raised:
            await step().verify(token, PERSON)
        assert raised.value.status == 401

    @pytest.mark.parametrize("rsa_first", [True, False])
    async def test_accepts_an_es256_token_whatever_the_order_of_the_keys_of_the_provider(self, rsa_first):
        pem, ec_jwk = ec_provider("ec1")
        keys = [KEY_SET["keys"][0], ec_jwk] if rsa_first else [ec_jwk, KEY_SET["keys"][0]]
        claims = await step(KeyLogin({"keys": keys})).verify(es256_token(pem, "ec1"), PERSON)
        assert claims["azp"] == KEY_CLIENT

    async def test_asks_again_for_an_es256_token_signed_with_another_key_when_the_provider_has_keys_of_two_kinds(self):
        _, ec_jwk = ec_provider("ec1")
        other_pem, _ = ec_provider("ec2")
        with pytest.raises(SshSessionError) as raised:
            await step(KeyLogin({"keys": [ec_jwk, KEY_SET["keys"][0]]})).verify(es256_token(other_pem, "ec1"), PERSON)
        assert raised.value.status == 401

    async def test_asks_again_for_an_rs256_token_of_a_rotated_key_when_an_ec_key_is_listed(self):
        _, ec_jwk = ec_provider("ec1")
        with pytest.raises(SshSessionError) as raised:
            await step(KeyLogin({"keys": [KEY_SET["keys"][0], ec_jwk]})).verify(
                key_token(key=key_login_provider()[0]), PERSON
            )
        assert raised.value.status == 401

    async def test_uses_the_key_the_token_names(self):
        other_pem, other_keys = key_login_provider()
        keys = {"keys": [KEY_SET["keys"][0], {**other_keys["keys"][0], "kid": "k2"}]}
        claims = await step(KeyLogin(keys)).verify(key_token(key=other_pem, kid="k2"), PERSON)
        assert claims["azp"] == KEY_CLIENT

    async def test_does_not_use_a_key_that_is_made_for_encryption(self):
        encryption_only = {"keys": [{**KEY_SET["keys"][0], "use": "enc"}]}
        with pytest.raises(SshSessionError) as raised:
            await step(KeyLogin(encryption_only)).verify(key_token(), PERSON)
        assert raised.value.status == 401


class TestTheClaims:
    @pytest.mark.parametrize("missing", ["aud", "exp"])
    async def test_asks_again_for_a_token_that_leaves_out_a_claim_that_is_checked(self, missing):
        with pytest.raises(SshSessionError) as raised:
            await step().verify(key_token(**{missing: None}), PERSON)
        assert raised.value.status == 401

    @pytest.mark.parametrize("setting", ["https://login.example/", "https://login.example"])
    @pytest.mark.parametrize("issued_by", ["https://login.example/", "https://login.example"])
    async def test_takes_the_issuer_with_or_without_the_slash_it_ends_in(self, setting, issued_by):
        claims = await step(key_issuer_url=setting).verify(key_token(iss=issued_by), PERSON)
        assert claims["iss"] == issued_by

    async def test_still_refuses_another_issuer(self):
        with pytest.raises(SshSessionError) as raised:
            await step(key_issuer_url="https://login.example/").verify(key_token(iss="https://evil.example/"), PERSON)
        assert raised.value.status == 401


class TestTheKeysOfTheProvider:
    @pytest.mark.parametrize("answer", [[1], "no keys", {"keys": "none"}, {"jwks": []}])
    async def test_says_that_the_provider_could_not_be_used_when_its_answer_is_not_a_set_of_keys(self, answer):
        with pytest.raises(SshSessionError) as raised:
            await step(KeyLogin(answer)).verify(key_token(), PERSON)
        assert raised.value.status == 502
