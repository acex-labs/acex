"""The coverage of the metric bindings, metric by vendor, or by OS:

python -m acex_devkit.metrics
python -m acex_devkit.metrics os
"""

import sys

from acex_devkit.metrics.binding import BindingCatalog
from acex_devkit.models.platform import OS, Vendor

print(BindingCatalog().coverage_table(OS if sys.argv[1:] == ["os"] else Vendor))
