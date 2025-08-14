from fastapi import APIRouter
from ..urlscan_tasks import run_for_today

router = APIRouter(prefix="/urlscan", tags=["urlscan"])

@router.post("/run-today")
def run_today():
    res = run_for_today.apply_async()
    return {"ok": True, "task_id": res.id}
