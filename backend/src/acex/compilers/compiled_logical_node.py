import inspect
import sys
import traceback
from collections.abc import Awaitable, Callable

from acex.config_map import ConfigMap, ConfigMapContext
from acex.configuration import Configuration
from acex.models.authorship import dump_with_audit
from acex_devkit.models.logical_node import LogicalNodeConfigResponse, LogicalNodeResponse


class CompiledLogicalNode:
    def __init__(self, configuration: Configuration, logical_node: dict, integrations):
        self.logical_node = logical_node
        self.configuration = configuration
        self.context = ConfigMapContext(logical_node, configuration, integrations)
        self.meta_data = {}  # Får inte heta "metadata" pga SQLModel
        self.processors = []
        self.completed_processors = []
        self.errors = []
        self.integrations = integrations

    @property
    def response(self) -> LogicalNodeResponse:
        return LogicalNodeResponse(**dump_with_audit(self.logical_node))

    @property
    def config_response(self) -> LogicalNodeConfigResponse:
        compiled = self.processors == self.completed_processors
        meta_data = {
            "compiled": compiled,
            "registered_processors": [str(x.__self__.__class__) for x in self.processors],
            "completed_processors": [str(x.__self__.__class__) for x in self.completed_processors],
            "errors": self.errors,
        }
        return LogicalNodeConfigResponse(
            **self.logical_node.model_dump(),
            configuration=self.configuration.to_json(),
            meta_data=meta_data,
        )

    def check_config_map_filter(self, config_map: ConfigMap):
        """
        Returns True if the config_map matches the logical node's filter.
        A ConfigMap without filters applies to every node.
        """
        if config_map.filters is None:
            return True
        for exp in config_map.filters.as_alternatives():
            match = exp.match(self.logical_node)
            if match is True:
                return True
        return False

    async def run_processor(self, processor):
        if inspect.iscoroutinefunction(processor):
            await processor(self.context)
        else:
            processor(self.context)

    async def compile(self):
        # run all registered processors
        for processor in self.processors:
            # Try each registered processor.
            try:
                await self.run_processor(processor)
                self.completed_processors.append(processor)
            except Exception as e:
                exc_type, exc_value, exc_tb = sys.exc_info()
                tb_list = traceback.format_tb(exc_tb)
                filtered_tb = tb_list[2:]
                tb_str = "".join(filtered_tb)

                self.errors.append({"processor": str(processor), "error": str(e), "traceback": tb_str})
                print(f"Error in processor {processor}: {e}")
                print(tb_str)
                continue

    def register(self, fn: Callable[[dict], dict | Awaitable[dict]]):
        """Register a new compile processor."""
        self.processors.append(fn)
