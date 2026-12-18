from acex.constants import BASE_URL
from acex.inventory.summary import InventorySummaryService
from acex_devkit.models.inventory_summary import InventorySummary
from fastapi import APIRouter


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    service = InventorySummaryService(automation_engine.db, automation_engine.inventory.placements)
    router.add_api_route(
        "/summary", service.summary, methods=["GET"], response_model=InventorySummary, tags=["Inventory"]
    )
    return router
