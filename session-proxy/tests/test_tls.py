import ssl

import pytest
from acex_session_proxy import tls
from acex_session_proxy.settings import ProxySettings

from tests.pki import Authority


def settings(authority: Authority, **overrides) -> ProxySettings:
    front = authority.issue("front", ["proxy.test"], server=True)
    back = authority.issue("back", ["proxy-client.test"], client=True)
    values = {
        "front_cert_file": front[0],
        "front_key_file": front[1],
        "front_ca_file": authority.ca_file,
        "broker_host": "broker.test",
        "back_cert_file": back[0],
        "back_key_file": back[1],
        "back_ca_file": authority.ca_file,
    }
    values.update(overrides)
    return ProxySettings(**values)


class TestTheContexts:
    def should_take_nothing_older_than_tls_1_3(self, tmp_path):
        chosen = settings(Authority(tmp_path))
        assert tls.server_context(chosen).minimum_version == ssl.TLSVersion.TLSv1_3
        assert tls.client_context(chosen).minimum_version == ssl.TLSVersion.TLSv1_3

    def should_require_a_certificate_from_the_broker(self, tmp_path):
        assert tls.server_context(settings(Authority(tmp_path))).verify_mode == ssl.CERT_REQUIRED

    def should_check_the_name_of_the_brokers_listener(self, tmp_path):
        context = tls.client_context(settings(Authority(tmp_path)))
        assert context.check_hostname is True
        assert context.verify_mode == ssl.CERT_REQUIRED


class TestNames:
    def should_read_the_dns_names_of_a_certificate(self):
        certificate = {"subjectAltName": (("DNS", "Broker.Internal"), ("IP Address", "10.0.0.1"), ("DNS", "b2"))}
        assert tls.dns_names(certificate) == {"broker.internal", "b2"}

    def should_read_none_from_a_missing_certificate(self):
        assert tls.dns_names(None) == set()
        assert tls.dns_names({}) == set()

    def should_let_in_a_certificate_with_an_allowed_name(self):
        tls.require_name({"subjectAltName": (("DNS", "broker.internal"),)}, ["Broker.Internal"])

    def should_turn_away_a_certificate_with_no_allowed_name(self):
        with pytest.raises(tls.TlsError):
            tls.require_name({"subjectAltName": (("DNS", "other"),)}, ["broker.internal"])

    def should_turn_away_a_certificate_with_no_names_at_all(self):
        with pytest.raises(tls.TlsError):
            tls.require_name({"subject": ((("commonName", "broker.internal"),),)}, ["broker.internal"])

    def should_let_every_certificate_from_the_authority_in_when_no_names_are_set(self):
        tls.require_name({"subjectAltName": (("DNS", "anything"),)}, [])
        tls.require_name(None, [])


class TestReloading:
    def should_keep_the_context_while_the_files_do_not_change(self, tmp_path):
        made = []
        path = tmp_path / "file"
        path.write_text("a")
        contexts = tls.Reloading(lambda: made.append(1) or object(), [str(path)])
        first = contexts.get()
        assert contexts.get() is first
        assert len(made) == 1

    def should_make_it_again_when_a_file_changes(self, tmp_path):
        path = tmp_path / "file"
        path.write_text("a")
        contexts = tls.Reloading(lambda: object(), [str(path)])
        first = contexts.get()
        path.write_text("bb")
        assert contexts.get() is not first

    def should_make_it_again_when_a_file_is_replaced_with_one_of_the_same_size(self, tmp_path):
        path = tmp_path / "file"
        path.write_text("a")
        contexts = tls.Reloading(lambda: object(), [str(path)])
        first = contexts.get()
        replacement = tmp_path / "new"
        replacement.write_text("b")
        import os

        os.utime(replacement, ns=(1, 1))
        replacement.replace(path)
        assert contexts.get() is not first


class TestTheSettings:
    def should_need_the_certificates_in_broker_mode(self):
        with pytest.raises(ValueError, match="FRONT_CERT_FILE"):
            ProxySettings(mode="broker")

    def should_need_nothing_in_local_mode(self):
        assert ProxySettings(mode="local").mode == "local"

    def should_read_the_allowed_names_as_a_list_of_words(self, monkeypatch, tmp_path):
        monkeypatch.setenv("ACEX_SESSION_PROXY_MODE", "local")
        monkeypatch.setenv("ACEX_SESSION_PROXY_FRONT_ALLOWED_NAMES", "a.test, b.test c.test")
        assert ProxySettings().front_allowed_names == ["a.test", "b.test", "c.test"]

    def should_default_the_name_of_the_broker_to_its_host(self, tmp_path):
        chosen = settings(Authority(tmp_path))
        assert chosen.broker_name == "broker.test"
        assert settings(Authority(tmp_path), broker_server_name="x.test").broker_name == "x.test"
