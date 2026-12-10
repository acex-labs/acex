from acex.models.regions import AvailabilityZone

from .adapter_base import AdapterBase


class AvailabilityZoneAdapter(AdapterBase):
    def create(self, zone: AvailabilityZone):
        if hasattr(self.plugin, "create"):
            return self.plugin.create(zone)

    def get(self, id: str) -> AvailabilityZone | None:
        if hasattr(self.plugin, "get"):
            return self.plugin.get(id)

    def query(self, filters: dict = None, extra_filters: list = None, limit: int = 100, offset: int = 0) -> dict:
        if hasattr(self.plugin, "query"):
            return self.plugin.query(filters, extra_filters=extra_filters, limit=limit, offset=offset)

    def update(self, id: str, zone):
        if hasattr(self.plugin, "update"):
            return self.plugin.update(id, zone)

    def delete(self, id: str):
        if hasattr(self.plugin, "delete"):
            return self.plugin.delete(id)
