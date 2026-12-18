"""Validate self-contained Kubernetes client certificate configurations."""

import binascii
from base64 import b64decode
from urllib.parse import urlsplit

import yaml


def valid_kubeconfig(value: str) -> bool:
    if not value or len(value) > 128 * 1024:
        return False
    try:
        doc = yaml.safe_load(value)
        (cluster_entry,) = doc["clusters"]
        (user_entry,) = doc["users"]
        (context_entry,) = doc["contexts"]
        cluster = cluster_entry["cluster"]
        user = user_entry["user"]
        context = context_entry["context"]
        if doc["apiVersion"] != "v1" or doc["kind"] != "Config":
            return False
        if set(cluster) != {"server", "certificate-authority-data"}:
            return False
        if set(user) != {"client-certificate-data", "client-key-data"}:
            return False
        if set(context) - {"cluster", "user", "namespace"}:
            return False
        names = (cluster_entry["name"], user_entry["name"], context_entry["name"])
        if not all(isinstance(name, str) and name for name in names):
            return False
        if (context["cluster"], context["user"], doc["current-context"]) != names:
            return False
        if not isinstance(cluster["server"], str):
            return False
        server = urlsplit(cluster["server"])
        if (
            server.scheme != "https"
            or not server.hostname
            or server.username is not None
            or server.query
            or server.fragment
            or server.path not in ("", "/")
        ):
            return False
        _ = server.port
        return all(
            isinstance(data, str) and bool(b64decode(data, validate=True))
            for data in (
                cluster["certificate-authority-data"],
                user["client-certificate-data"],
                user["client-key-data"],
            )
        )
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError, binascii.Error, yaml.YAMLError):
        return False
