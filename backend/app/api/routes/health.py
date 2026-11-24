from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from ...core.responses import failure, success
from ...db.session import get_db

router = APIRouter(prefix="/health", tags=["health"])
logger = logging.getLogger(__name__)


@router.get("/live")
def live(request: Request) -> object:
    return success(request, {"status": "alive"})


@router.get("/ready")
def ready(request: Request, db: Session = Depends(get_db)) -> object:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning(
            "database readiness check failed",
            extra={
                "error_type": type(exc).__name__,
                "request_id": request.state.request_id,
            },
        )
        return failure(
            request,
            status_code=503,
            code="DEPENDENCY_UNAVAILABLE",
            message="数据库不可用",
            data={"status": "not_ready", "database": "down"},
        )
    return success(request, {"status": "ready", "database": "up"})
