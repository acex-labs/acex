---
kind: added
title: A service account can log in with a private key instead of a secret
audience: developer
---
Set `ACEX_CLIENT_KEY_FILE` to a PEM private key (RSA, or EC on P-256, P-384 or
P-521) in place of `ACEX_CLIENT_SECRET`. Each time the client asks for a token
it signs a short assertion (`private_key_jwt`, RFC 7523) and the identity
provider checks it against the certificate it holds for the client. The file is
read again for every token request, so a key that is replaced on disk is used
from then on.

`ACEX_CLIENT_CERT_FILE` adds the certificate's thumbprint to the assertion, for
an identity provider that finds the key that way. `ACEX_CLIENT_KEY_ID` adds a
`kid`; leave it out with Keycloak, which then looks for a key of that name and
refuses the login. `ACEX_CLIENT_ASSERTION_AUDIENCE` sets who the assertion is
for; it is the token endpoint unless you name another, which Keycloak accepts
as the issuer URL too. Setting both a secret and a key file is an error.
Text pasted where a file is expected is refused without repeating it.

The new classes are `ClientAssertionAuth`, `ClientLoginError` and
`ClientKeyError` in `acex_client.auth`; both errors are `AcexError`s, so code
that catches those also catches a refused key. They need the `cryptography`
package: install `acex-client[certificate]`.
