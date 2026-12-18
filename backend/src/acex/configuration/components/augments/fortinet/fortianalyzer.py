"""
Logging to FortiAnalyzer Cloud, which FortiOS keeps in a table of its own and no other vendor has.

Renders to ``config log fortianalyzer-cloud setting``. It mounts on the logging configuration, as the Cisco logging
augments do.
"""

from typing import Literal

from acex.configuration.components.augments.base import Augment
from acex.configuration.components.system.logging import LoggingConfig
from acex_devkit.models import AttributeValue
from acex_devkit.models.composed_configuration import AugmentAttributes


class FortinetFortiOSFortiAnalyzerCloudAttributes(AugmentAttributes):
    "Whether the FortiGate sends its logs to FortiAnalyzer Cloud, and how often."

    type: Literal["fortinet_fortios_fortianalyzer_cloud"] = "fortinet_fortios_fortianalyzer_cloud"
    enabled: AttributeValue[bool] | None = None
    upload_option: AttributeValue[Literal["realtime", "1-minute", "5-minute"]] | None = None


class FortinetFortiOSFortiAnalyzerCloud(Augment):
    type = "fortinet_fortios_fortianalyzer_cloud"
    model_cls = FortinetFortiOSFortiAnalyzerCloudAttributes
    valid_targets = (LoggingConfig,)
    default_vendor = "fortinet"
