"""Helpers shared by remote version sources."""

import os
import ssl
from datetime import date, datetime

import httpx
import truststore
from packaging.version import InvalidVersion, Version

TIMEOUT = 15.0


def version(value: str) -> Version:
    value = value.strip()
    if value[:1].lower() == "v":
        value = value[1:]
    return Version(value)


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_date(value: str | bool | None) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def fetch_source(url: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
    if os.getenv("SSL_CERT_FILE") or os.getenv("SSL_CERT_DIR"):
        verify = True  # Let HTTPX honor the deployment's explicit CA override.
    else:
        verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    response = httpx.get(url, headers=headers, timeout=TIMEOUT, verify=verify)
    response.raise_for_status()
    return response


def get_json(url: str, *, headers: dict[str, str] | None = None):
    return fetch_source(url, headers=headers).json()


__all__ = ["InvalidVersion", "fetch_source", "get_json", "parse_date", "parse_datetime", "version"]
