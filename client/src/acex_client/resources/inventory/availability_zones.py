from acex_devkit.models.availability_zone import (
    AvailabilityZoneCreate,
    AvailabilityZoneResponse,
    AvailabilityZoneUpdate,
)

from acex_client.resources.base import (
    CreateMixin,
    DeleteMixin,
    GetMixin,
    ListMixin,
    Resource,
    UpdateMixin,
)


class AvailabilityZones(Resource, GetMixin, ListMixin, CreateMixin, UpdateMixin, DeleteMixin):
    path = "/inventory/availability_zones"
    response_model = AvailabilityZoneResponse
    list_model = AvailabilityZoneResponse
    create_model = AvailabilityZoneCreate
    update_model = AvailabilityZoneUpdate
