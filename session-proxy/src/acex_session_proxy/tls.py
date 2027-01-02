"""Mutual TLS toward the broker. The files are read again when they change, so that a renewed certificate is used by
the next connection without a restart."""

import os
import ssl

from acex_session_proxy.settings import ProxySettings


class TlsError(Exception):
    """A certificate or a name is not what the proxy needs."""


class Reloading:
    """A TLS context that is made again when one of its files has changed."""

    def __init__(self, make, files: list[str]):
        self._make = make
        self._files = files
        self._stamp: tuple | None = None
        self._context: ssl.SSLContext | None = None

    def _stamp_of(self) -> tuple:
        return tuple((os.stat(path).st_mtime_ns, os.stat(path).st_size) for path in self._files)

    def get(self) -> ssl.SSLContext:
        stamp = self._stamp_of()
        if stamp != self._stamp or self._context is None:
            self._context = self._make()
            self._stamp = stamp
        return self._context


def server_context(settings: ProxySettings) -> ssl.SSLContext:
    """The context of the listener the broker dials: TLS 1.3, and a client certificate from the broker's CA."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(settings.front_cert_file, settings.front_key_file)
    context.load_verify_locations(cafile=settings.front_ca_file)
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def client_context(settings: ProxySettings) -> ssl.SSLContext:
    """The context of the connection to the broker's internal listener: TLS 1.3, the proxy's own certificate and the
    name of the listener checked."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(settings.back_cert_file, settings.back_key_file)
    context.load_verify_locations(cafile=settings.back_ca_file)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def server_contexts(settings: ProxySettings) -> Reloading:
    return Reloading(
        lambda: server_context(settings),
        [settings.front_cert_file, settings.front_key_file, settings.front_ca_file],
    )


def client_contexts(settings: ProxySettings) -> Reloading:
    return Reloading(
        lambda: client_context(settings),
        [settings.back_cert_file, settings.back_key_file, settings.back_ca_file],
    )


def dns_names(peer_certificate: dict | None) -> set[str]:
    """The DNS names a certificate carries, as `getpeercert()` gives it."""
    if not peer_certificate:
        return set()
    return {value.lower() for kind, value in peer_certificate.get("subjectAltName", ()) if kind == "DNS"}


def require_name(peer_certificate: dict | None, allowed: list[str]) -> None:
    """Refuse a peer whose certificate carries none of the allowed DNS names. With no names set, every certificate that
    came from the CA is let in."""
    if not allowed:
        return
    if not dns_names(peer_certificate) & {name.lower() for name in allowed}:
        raise TlsError("the certificate of the peer carries none of the allowed DNS names")
