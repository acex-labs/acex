"""The coverage of the metric bindings, metric by vendor:

python -m acex_devkit.metrics
"""

from acex_devkit.metrics.binding import BindingCatalog

print(BindingCatalog().coverage_table())
