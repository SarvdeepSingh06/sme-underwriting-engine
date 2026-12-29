"""Database repository layer (no business rules or HTTP logic)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def check_db_health(db: Session) -> bool:
    """Verify database connectivity with a lightweight SELECT 1 query."""
    try:
        result = db.execute(text("SELECT 1")).scalar_one()
        return result == 1
    except SQLAlchemyError:
        return False
