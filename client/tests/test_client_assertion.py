import base64
import hashlib
import json
import traceback
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from acex_client.auth import (
    ClientAssertionAuth,
    ClientCredentialsAuth,
    ClientKeyError,
    ClientLoginError,
    client_assertion,
    create_auth_provider,
)
from acex_client.exceptions import AcexError
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils
from cryptography.x509.oid import NameOID

ISSUER = "http://idp/realms/acex"
TOKEN_URL = "http://idp/realms/acex/protocol/openid-connect/token"
API = "http://test/api/v1"


def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def certificate_for(key) -> x509.Certificate:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "session-proxy")])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )


def cert_pem(cert) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def decoded(assertion: str):
    header, claims, signature = assertion.split(".")
    return json.loads(unb64(header)), json.loads(unb64(claims)), unb64(signature), f"{header}.{claims}".encode()


def verify(key, header, signature, signing_input):
    public = key.public_key()
    if header["alg"] == "RS256":
        public.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        return
    digest = {"ES256": hashes.SHA256, "ES384": hashes.SHA384, "ES512": hashes.SHA512}[header["alg"]]()
    half = len(signature) // 2
    der = utils.encode_dss_signature(int.from_bytes(signature[:half], "big"), int.from_bytes(signature[half:], "big"))
    public.verify(der, signing_input, ec.ECDSA(digest))


@pytest.fixture
def idp():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{ISSUER}/.well-known/openid-configuration").mock(
            return_value=httpx.Response(200, json={"token_endpoint": TOKEN_URL})
        )
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 300}))
        yield mock


def sent(mock, index=-1) -> dict[str, str]:
    body = mock.calls[index].request.content.decode()
    return {name: values[0] for name, values in parse_qs(body).items()}


def token_calls(idp):
    return [call for call in idp.calls if call.request.url == TOKEN_URL]


def login(tmp_path, key=None, cert=False, key_id=None, audience=None):
    key = key or rsa_key()
    key_file = tmp_path / "client.key"
    key_file.write_bytes(pem(key))
    cert_file = None
    if cert:
        cert_file = tmp_path / "client.crt"
        cert_file.write_bytes(cert_pem(certificate_for(key)))
    auth = ClientAssertionAuth(
        "session-proxy",
        str(key_file),
        ISSUER,
        True,
        cert_file=str(cert_file) if cert_file else None,
        key_id=key_id,
        audience=audience,
    )
    return auth, key


class TestTheAssertion:
    def test_is_sent_in_place_of_a_secret(self, idp, tmp_path):
        auth, _ = login(tmp_path)

        assert auth.get_token() == "tok"

        form = sent(idp.routes[1])
        assert form["grant_type"] == "client_credentials"
        assert form["client_id"] == "session-proxy"
        assert form["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        assert "client_secret" not in form

    def test_names_the_client_and_the_token_endpoint_and_is_signed_by_the_key(self, idp, tmp_path):
        auth, key = login(tmp_path)
        auth.get_token()

        header, claims, signature, signing_input = decoded(sent(idp.routes[1])["client_assertion"])

        assert header == {"alg": "RS256", "typ": "JWT"}
        assert claims["iss"] == claims["sub"] == "session-proxy"
        assert claims["aud"] == TOKEN_URL
        assert 0 < claims["exp"] - claims["iat"] <= 60
        verify(key, header, signature, signing_input)

    def test_is_for_the_audience_it_is_given_in_place_of_the_token_endpoint(self, idp, tmp_path):
        auth, _ = login(tmp_path, audience=ISSUER)
        auth.get_token()

        assert decoded(sent(idp.routes[1])["client_assertion"])[1]["aud"] == ISSUER

    @pytest.mark.parametrize(
        ("curve", "algorithm"),
        [(ec.SECP256R1(), "ES256"), (ec.SECP384R1(), "ES384"), (ec.SECP521R1(), "ES512")],
    )
    def test_is_signed_with_an_ec_key_on_its_own_curve(self, idp, tmp_path, curve, algorithm):
        auth, key = login(tmp_path, key=ec.generate_private_key(curve))
        auth.get_token()

        header, _, signature, signing_input = decoded(sent(idp.routes[1])["client_assertion"])

        assert header["alg"] == algorithm
        verify(key, header, signature, signing_input)

    def test_is_new_for_each_request(self, idp, tmp_path):
        auth, _ = login(tmp_path)
        auth.get_token()
        auth._expires_at = 0
        auth.get_token()

        first, second = (decoded(sent(idp.routes[1], i)["client_assertion"])[1] for i in (0, 1))
        assert first["jti"] != second["jti"]

    def test_tells_the_key_by_id_when_it_is_given_one(self, idp, tmp_path):
        auth, _ = login(tmp_path, cert=True, key_id="proxy-2027")
        auth.get_token()

        header = decoded(sent(idp.routes[1])["client_assertion"])[0]

        assert header["kid"] == "proxy-2027"

    def test_has_the_thumbprint_of_the_certificate_in_the_file(self, idp, tmp_path):
        auth, _ = login(tmp_path, cert=True)
        auth.get_token()

        header = decoded(sent(idp.routes[1])["client_assertion"])[0]

        der = x509.load_pem_x509_certificate((tmp_path / "client.crt").read_bytes()).public_bytes(
            serialization.Encoding.DER
        )
        assert unb64(header["x5t#S256"]) == hashlib.sha256(der).digest()
        assert unb64(header["x5t"]) == hashlib.sha1(der).digest()
        assert "kid" not in header


class TestTheToken:
    def test_is_kept_until_it_is_about_to_end(self, idp, tmp_path):
        auth, _ = login(tmp_path)
        auth.get_token()
        auth.get_token()
        assert len(token_calls(idp)) == 1

        auth._expires_at = 0
        auth.get_token()
        assert len(token_calls(idp)) == 2

    def test_is_asked_for_with_the_key_as_it_is_in_the_file_then(self, idp, tmp_path):
        auth, old = login(tmp_path)
        auth.get_token()
        new = rsa_key()
        (tmp_path / "client.key").write_bytes(pem(new))
        auth._expires_at = 0
        auth.get_token()

        header, _, signature, signing_input = decoded(sent(idp.routes[1])["client_assertion"])
        verify(new, header, signature, signing_input)
        with pytest.raises(InvalidSignature):
            verify(old, header, signature, signing_input)

    def test_a_refusal_says_what_the_identity_provider_said(self, idp, tmp_path):
        idp.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                401,
                json={"error": "invalid_client", "error_description": "Invalid client or Invalid client credentials"},
            )
        )
        auth, _ = login(tmp_path)

        with pytest.raises(httpx.HTTPStatusError, match="401.*invalid_client: Invalid client or Invalid client"):
            auth.get_token()

    def test_a_refusal_without_json_still_says_its_status(self, idp, tmp_path):
        idp.post(TOKEN_URL).mock(return_value=httpx.Response(502, text="bad gateway"))
        auth, _ = login(tmp_path)

        with pytest.raises(httpx.HTTPStatusError, match="502.*bad gateway"):
            auth.get_token()

    def test_a_login_with_a_secret_is_refused_the_same_way(self, idp):
        idp.post(TOKEN_URL).mock(
            return_value=httpx.Response(401, json={"error": "unauthorized_client", "error_description": "no secret"})
        )
        auth = ClientCredentialsAuth("acex-agents", "wrong", ISSUER, True)

        with pytest.raises(httpx.HTTPStatusError, match="unauthorized_client: no secret"):
            auth.get_token()


class TestASecretLogin:
    def test_still_sends_the_secret(self, idp):
        ClientCredentialsAuth("acex-agents", "s3cret", ISSUER, True).get_token()

        assert sent(idp.routes[1]) == {
            "grant_type": "client_credentials",
            "client_id": "acex-agents",
            "client_secret": "s3cret",
        }


class TestAKeyThatCannotBeUsed:
    def test_a_missing_file_is_named(self, idp, tmp_path):
        with pytest.raises(ClientKeyError, match=r"key file .*absent\.key cannot be read"):
            ClientAssertionAuth("c", str(tmp_path / "absent.key"), ISSUER, True)

    def test_a_file_that_is_not_a_key_is_named(self, idp, tmp_path):
        (tmp_path / "x.key").write_text("not a key")
        with pytest.raises(ClientKeyError, match=r"x\.key does not hold a PEM private key"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True)

    def test_a_key_with_a_passphrase_is_refused(self, idp, tmp_path):
        (tmp_path / "x.key").write_bytes(
            rsa_key().private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(b"pp"),
            )
        )
        with pytest.raises(ClientKeyError, match="passphrase"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True)

    def test_a_kind_of_key_that_is_not_supported_is_refused(self, idp, tmp_path):
        (tmp_path / "x.key").write_bytes(pem(ed25519.Ed25519PrivateKey.generate()))
        with pytest.raises(ClientKeyError, match="RSA key or an EC key"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True)

    def test_a_certificate_for_another_key_is_refused(self, idp, tmp_path):
        (tmp_path / "x.key").write_bytes(pem(rsa_key()))
        (tmp_path / "x.crt").write_bytes(cert_pem(certificate_for(rsa_key())))
        with pytest.raises(ClientKeyError, match="is not for the key"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True, cert_file=str(tmp_path / "x.crt"))

    def test_a_certificate_file_that_is_not_one_is_named(self, idp, tmp_path):
        (tmp_path / "x.key").write_bytes(pem(rsa_key()))
        (tmp_path / "x.crt").write_text("nothing")
        with pytest.raises(ClientKeyError, match=r"x\.crt does not hold a PEM certificate"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True, cert_file=str(tmp_path / "x.crt"))

    @pytest.mark.parametrize("key", [rsa_key, lambda: ec.generate_private_key(ec.SECP256R1())])
    def test_a_key_given_as_text_and_not_as_a_path_is_refused_without_repeating_it(self, idp, key):
        text = pem(key()).decode()
        body_lines = [line for line in text.splitlines() if line and not line.startswith("-----")]

        with pytest.raises(ClientKeyError, match="not as the path of a file") as refused:
            ClientAssertionAuth("c", text, ISSUER, True)

        shown = "".join(traceback.format_exception(refused.value))
        assert not [line for line in body_lines if line in shown]
        assert "BEGIN" not in shown

    def test_a_value_too_long_for_a_path_is_not_repeated_whole(self, idp):
        value = "A" * 5000

        with pytest.raises(ClientKeyError, match="cannot be read") as refused:
            ClientAssertionAuth("c", value, ISSUER, True)

        shown = "".join(traceback.format_exception(refused.value))
        assert value not in shown
        assert len(str(refused.value)) < 300

    def test_a_certificate_given_as_text_is_refused_too(self, idp, tmp_path):
        (tmp_path / "x.key").write_bytes(pem(rsa_key()))
        text = cert_pem(certificate_for(rsa_key())).decode()
        with pytest.raises(ClientKeyError, match="certificate is given as text"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True, cert_file=text)

    def test_the_errors_of_the_login_are_errors_of_the_client_and_still_runtime_errors(self):
        assert issubclass(ClientKeyError, (ClientLoginError, AcexError, RuntimeError))
        assert issubclass(ClientLoginError, (AcexError, RuntimeError))

    def test_a_key_removed_after_the_start_is_named_at_the_next_request(self, idp, tmp_path):
        auth, _ = login(tmp_path)
        (tmp_path / "client.key").unlink()
        auth._expires_at = 0
        with pytest.raises(ClientKeyError, match="cannot be read"):
            auth.get_token()

    def test_the_missing_cryptography_package_is_explained(self, idp, tmp_path, monkeypatch):
        (tmp_path / "x.key").write_bytes(pem(rsa_key()))
        monkeypatch.setattr(client_assertion, "x509", None)
        with pytest.raises(ClientKeyError, match=r"acex-client\[certificate\]"):
            ClientAssertionAuth("c", str(tmp_path / "x.key"), ISSUER, True)


class TestWhichLoginIsChosen:
    @pytest.fixture(autouse=True)
    def env(self, monkeypatch, idp):
        for name in (
            "ACEX_CLIENT_ID",
            "ACEX_CLIENT_SECRET",
            "ACEX_CLIENT_KEY_FILE",
            "ACEX_CLIENT_CERT_FILE",
            "ACEX_CLIENT_KEY_ID",
            "ACEX_CLIENT_ASSERTION_AUDIENCE",
            "ACEX_ISSUER_URL",
            "ACEX_VERIFY_SSL",
        ):
            monkeypatch.delenv(name, raising=False)
        idp.get(f"{API}/auth/config").mock(
            return_value=httpx.Response(200, json={"enabled": True, "authority": ISSUER, "client_id": "session-proxy"})
        )

    def test_a_key_file_gives_the_key_login(self, monkeypatch, tmp_path):
        key_file = tmp_path / "client.key"
        key_file.write_bytes(pem(rsa_key()))
        monkeypatch.setenv("ACEX_CLIENT_KEY_FILE", str(key_file))

        assert isinstance(create_auth_provider(API), ClientAssertionAuth)

    def test_it_reads_the_certificate_and_the_key_id_too(self, monkeypatch, tmp_path):
        auth, _ = login(tmp_path, cert=True)
        monkeypatch.setenv("ACEX_CLIENT_KEY_FILE", str(tmp_path / "client.key"))
        monkeypatch.setenv("ACEX_CLIENT_CERT_FILE", str(tmp_path / "client.crt"))
        monkeypatch.setenv("ACEX_CLIENT_KEY_ID", "proxy-2027")

        chosen = create_auth_provider(API)
        chosen.get_token()

        header = decoded(chosen._client_fields()["client_assertion"])[0]
        assert header["kid"] == "proxy-2027"
        assert "x5t#S256" in header

    def test_it_reads_the_audience_too(self, monkeypatch, tmp_path):
        login(tmp_path)
        monkeypatch.setenv("ACEX_CLIENT_KEY_FILE", str(tmp_path / "client.key"))
        monkeypatch.setenv("ACEX_CLIENT_ASSERTION_AUDIENCE", ISSUER)

        chosen = create_auth_provider(API)

        assert decoded(chosen._client_fields()["client_assertion"])[1]["aud"] == ISSUER

    def test_a_secret_gives_the_secret_login(self, monkeypatch):
        monkeypatch.setenv("ACEX_CLIENT_SECRET", "s3cret")

        assert isinstance(create_auth_provider(API), ClientCredentialsAuth)

    def test_a_secret_and_a_key_file_together_are_refused(self, monkeypatch, tmp_path):
        monkeypatch.setenv("ACEX_CLIENT_SECRET", "s3cret")
        monkeypatch.setenv("ACEX_CLIENT_KEY_FILE", str(tmp_path / "client.key"))

        with pytest.raises(ClientLoginError, match="either ACEX_CLIENT_SECRET or ACEX_CLIENT_KEY_FILE") as refused:
            create_auth_provider(API)
        assert isinstance(refused.value, (AcexError, RuntimeError))

    def test_an_empty_key_file_setting_is_no_key_login(self, monkeypatch):
        monkeypatch.setenv("ACEX_CLIENT_SECRET", "s3cret")
        monkeypatch.setenv("ACEX_CLIENT_KEY_FILE", "")

        assert isinstance(create_auth_provider(API), ClientCredentialsAuth)
