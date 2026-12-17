"""Logging to FortiAnalyzer Cloud on a FortiGate: read from `show full-configuration`, written and patched."""

import pytest
from acex.configuration.components.augments.fortinet import FortinetFortiOSFortiAnalyzerCloud, FortinetFortiOSInterface
from acex.configuration.components.interfaces.interfaces import Loopback
from acex.configuration.components.system.logging import LoggingConfig
from acex.configuration.components.system.system import HostName
from acex.configuration.components.vlan.vlan import Vlan
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.models.composed_configuration import ComposedConfiguration
from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec

AUGMENT = "fortinet_fortios_fortianalyzer_cloud"

DISABLED = """\
config log fortianalyzer-cloud setting
    set status disable
end
config system global
    set hostname "FGT-1"
end
"""

# A setting that is on shows all it holds, most of it with its default.
ENABLED = """\
config log fortianalyzer-cloud setting
    set status enable
    set ips-archive disable
    set certificate-verification enable
    set upload-option 5-minute
    set max-log-rate 0
end
config system global
    set hostname "FGT-1"
end
"""


def composed(*components) -> ComposedConfiguration:
    """What the backend hands a driver: composed from components, and through JSON, as it is kept."""
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    model = configuration.as_model()
    return type(model).model_validate_json(model.model_dump_json())


def declared(enabled: bool | None = True, upload_option: str | None = "realtime", *others) -> ComposedConfiguration:
    settings = {"enabled": enabled, "upload_option": upload_option}
    return composed(FortinetFortiOSFortiAnalyzerCloud(**{k: v for k, v in settings.items() if v is not None}), *others)


def read(text: str):
    return FortinetFortiOSCodec().parse(text, None)


def patch(desired: ComposedConfiguration, observed: str = DISABLED, prune: bool = False):
    codec = FortinetFortiOSCodec()
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read(observed).configuration)
    return codec.render_patch(diff.scoped([], prune), None)


def augment(text: str):
    return read(text).configuration.system.logging.config.augments[AUGMENT]


def test_a_setting_that_is_off_is_read_as_disabled():
    assert augment(DISABLED).enabled.value is False
    assert getattr(augment(DISABLED), "upload_option", None) is None


def test_a_setting_that_is_on_is_read_with_its_upload_option():
    read_back = augment(ENABLED)

    assert read_back.enabled.value is True
    assert read_back.upload_option.value == "5-minute"


def test_what_the_syntax_has_no_line_for_is_left_unmatched():
    unmatched = [entry.line.strip() for entry in read(ENABLED).metadata.unmatched]

    assert "set ips-archive disable" in unmatched
    assert "set max-log-rate 0" in unmatched
    assert "set status enable" not in unmatched


def test_the_setting_is_written_in_its_own_table():
    result = FortinetFortiOSCodec().render(declared(), None)

    assert (
        "config log fortianalyzer-cloud setting\n    set status enable\n    set upload-option realtime\nend"
        in result.payload
    )


def test_what_is_written_reads_back_the_same():
    result = FortinetFortiOSCodec().render(declared(), None)

    assert augment(result.payload).enabled.value is True
    assert augment(result.payload).upload_option.value == "realtime"


def test_turning_it_on_sends_the_setting_whole():
    result = patch(declared())

    assert result.payload == (
        "config log fortianalyzer-cloud setting\n    set status enable\n    set upload-option realtime\nend"
    )
    assert result.metadata.unrendered == []


def test_a_device_that_matches_gets_an_empty_patch():
    result = patch(declared(upload_option="5-minute"), ENABLED)

    assert result.payload == ""
    assert result.metadata.unrendered == []


def test_a_changed_upload_option_is_sent_with_the_status():
    result = patch(declared(upload_option="1-minute"), ENABLED)

    assert result.payload == (
        "config log fortianalyzer-cloud setting\n    set status enable\n    set upload-option 1-minute\nend"
    )


def test_turning_it_off_sends_only_the_status():
    result = patch(declared(enabled=False, upload_option=None), ENABLED)

    assert result.payload == "config log fortianalyzer-cloud setting\n    set status disable\nend"
    assert result.metadata.unrendered == []


def test_with_no_status_declared_only_the_option_is_sent():
    result = patch(declared(enabled=None, upload_option="1-minute"), ENABLED)

    assert result.payload == "config log fortianalyzer-cloud setting\n    set upload-option 1-minute\nend"


def test_a_fortigate_without_the_table_is_given_the_setting():
    result = patch(declared(), 'config system global\n    set hostname "FGT-1"\nend\n')

    assert "set status enable" in result.payload
    assert result.metadata.unrendered == []


def test_it_is_sent_last_since_what_follows_the_question_it_asks_is_lost():
    hostname = HostName(name="h", value="ACEX-TEST")
    loopback = Loopback(name="loopback0", index=0, ipv4="198.18.255.1/32")
    services = FortinetFortiOSInterface(target=loopback, role="lan", allowaccess=["ping"])

    result = patch(declared(True, "realtime", hostname, Vlan(name="core", vlan_id=101), loopback, services))

    lines = result.payload.splitlines()
    assert lines[:1] != ["config log fortianalyzer-cloud setting"]
    assert result.payload.endswith(
        "config log fortianalyzer-cloud setting\n    set status enable\n    set upload-option realtime\nend"
    )
    assert result.payload.count("config log fortianalyzer-cloud setting") == 1
    assert 'set hostname "ACEX-TEST"' in result.payload
    assert 'edit "loopback0"' in result.payload


def test_what_is_declared_for_the_log_settings_without_a_line_is_unrendered():
    result = patch(declared(True, "realtime", LoggingConfig(severity="INFORMATIONAL")))

    assert "set status enable" in result.payload
    assert ["system", "logging", "config"] in result.metadata.unrendered


def test_with_prune_a_setting_that_is_not_declared_is_left_as_it_is():
    result = patch(composed(HostName(name="h", value="FGT-1")), ENABLED, prune=True)

    assert result.payload == ""
    assert ["system", "logging", "config", "augments", AUGMENT] in result.metadata.unrendered


def test_it_mounts_on_the_logging_configuration_and_nowhere_else():
    FortinetFortiOSFortiAnalyzerCloud(enabled=True)

    with pytest.raises(ValueError, match="cannot target"):
        FortinetFortiOSFortiAnalyzerCloud(target=Vlan(name="core", vlan_id=101), enabled=True)


def test_an_upload_option_fortios_does_not_have_is_refused():
    with pytest.raises(ValueError):
        FortinetFortiOSFortiAnalyzerCloud(enabled=True, upload_option="daily")
