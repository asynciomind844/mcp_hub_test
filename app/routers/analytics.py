from fastapi import APIRouter, Request

from app import database as db
from app.routers.views import templates

router = APIRouter()


@router.get("/analytics")
async def analytics(request: Request):
    return templates.TemplateResponse(request, "analytics.html")


@router.get("/api/calls")
def calls():
    rows, limited = db.recent_calls(5000)
    return {"calls": rows, "limited": limited}
