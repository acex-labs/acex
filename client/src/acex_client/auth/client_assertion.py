import base64
import json
import time
import uuid
from pathlib import Path

from ..exceptions import AcexError
from .token_endpoint import TokenEndpointAuth

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
except ImportError:
    x509 = None

ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"

#: How long an assertion is good for. Short, as an identity provider may cap it (Keycloak's default is 60 seconds).
ASSERTION_SECONDS = 30

_EC_CURVES = {"secp256r1": ("ES256", 32), "secp384r1": ("ES384", 48), "secp521r1": ("ES512", 66)}


class ClientLoginError(AcexError, RuntimeError):
    """The login of the client cannot be set up from how it is configured."""


class ClientKeyError(ClientLoginError):
    """The key or the certificate of the client cannot be used."""


class ClientAssertionAuth(TokenEndpointAuth):
    """A service account that proves itself with a private key instead of a secret: each time it asks for a token it
    signs a short assertion about itself (RFC 7523, `private_key_jwt`) and the identity provider checks the signature
    against the certificate or key it holds for the client.

    The files are read again at every token request, so a key that is replaced on disk is used from the next request.
    `cert_file` is needed only by an identity provider that finds the key by the certificate's thumbprint (Entra);
    `key_id` only by one that finds it by `kid`. `audience` is who the assertion is for: the token endpoint that the
    identity provider names, unless another is given (some want the issuer).
    """

    def __init__(
        self,
        client_id: str,
        key_file: str,
        issuer_url: str,
        verify_ssl: bool,
        cert_file: str | None = None,
        key_id: str | None = None,
        audience: str | None = None,
    ):
        self._key_file = key_file
        self._cert_file = cert_file
        self._key_id = key_id
        self._audience = audience
        self._load()
        super().__init__(client_id, issuer_url, verify_ssl)

    def _client_fields(self) -> dict[str, str]:
        return {
            "client_id": self._client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._assertion(),
        }

    def _assertion(self) -> str:
        key, algorithm, extra_header = self._load()
        now = int(time.time())
        header = {"alg": algorithm, "typ": "JWT", **extra_header}
        claims = {
            "iss": self._client_id,
            "sub": self._client_id,
            "aud": self._audience or self._token_url,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + ASSERTION_SECONDS,
        }
        signing_input = f"{_part(header)}.{_part(claims)}".encode("ascii")
        return f"{signing_input.decode('ascii')}.{_b64(_sign(key, algorithm, signing_input))}"

    def _load(self):
        if x509 is None:
            raise ClientKeyError("Login with a key needs the cryptography package: install `acex-client[certificate]`.")
        key = _read_key(self._key_file)
        algorithm = _algorithm_of(key, self._key_file)
        header = {"kid": self._key_id} if self._key_id else {}
        if self._cert_file:
            cert = _read_certificate(self._cert_file)
            if _public_bytes(cert.public_key()) != _public_bytes(key.public_key()):
                raise ClientKeyError(f"The certificate {self._cert_file} is not for the key {self._key_file}.")
            header["x5t#S256"] = _b64(cert.fingerprint(hashes.SHA256()))
            header["x5t"] = _b64(cert.fingerprint(hashes.SHA1()))
        return key, algorithm, header


def _refuse_text(value: str, what: str) -> None:
    """A variable that was filled with the key itself, as a variable for a secret is, and not with the path of a file.
    The error is not to repeat it: it goes to a log."""
    if "-----BEGIN" in value or "\n" in value or "\r" in value:
        raise ClientKeyError(
            f"The {what} is given as text, not as the path of a file. Save it in a file and name the file."
        )


def _shown(path: str) -> str:
    """A path as an error shows it: one too long to be a path is cut, in case it is not one."""
    return path if len(path) <= 200 else path[:40] + "..."


def _read_key(path: str):
    _refuse_text(path, "private key")
    try:
        return serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    except OSError as exc:
        raise ClientKeyError(f"The key file {_shown(path)} cannot be read: {exc.strerror or exc}") from None
    except TypeError as exc:
        raise ClientKeyError(f"The key in {path} is protected by a passphrase, which is not supported.") from exc
    except ValueError as exc:
        raise ClientKeyError(f"The file {_shown(path)} does not hold a PEM private key.") from exc


def _read_certificate(path: str):
    _refuse_text(path, "certificate")
    try:
        return x509.load_pem_x509_certificate(Path(path).read_bytes())
    except OSError as exc:
        raise ClientKeyError(f"The certificate file {_shown(path)} cannot be read: {exc.strerror or exc}") from None
    except ValueError as exc:
        raise ClientKeyError(f"The file {path} does not hold a PEM certificate.") from exc


def _algorithm_of(key, path: str) -> str:
    if isinstance(key, rsa.RSAPrivateKey):
        return "RS256"
    if isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name in _EC_CURVES:
        return _EC_CURVES[key.curve.name][0]
    raise ClientKeyError(f"The key in {path} cannot be used: use an RSA key or an EC key on P-256, P-384 or P-521.")


def _sign(key, algorithm: str, data: bytes) -> bytes:
    if algorithm == "RS256":
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    size = next(size for name, size in _EC_CURVES.values() if name == algorithm)
    digest = {"ES256": hashes.SHA256, "ES384": hashes.SHA384, "ES512": hashes.SHA512}[algorithm]()
    r, s = utils.decode_dss_signature(key.sign(data, ec.ECDSA(digest)))
    return r.to_bytes(size, "big") + s.to_bytes(size, "big")


def _public_bytes(public_key) -> bytes:
    return public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _part(value: dict) -> str:
    return _b64(json.dumps(value, separators=(",", ":")).encode("utf-8"))


__all__ = ["ASSERTION_TYPE", "ClientAssertionAuth", "ClientKeyError", "ClientLoginError"]
