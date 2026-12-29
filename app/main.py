from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.routers.auth import router as auth_router
from app.routers.services import router as services_router
from app.routers.providers import router as providers_router
from app.routers.appointments import router as appointments_router
from pathlib import Path
from fastapi.staticfiles import StaticFiles

app = FastAPI(title=settings.app_name, version=settings.app_version, debug=settings.debug)
app.include_router(auth_router)
app.include_router(services_router)
app.include_router(providers_router)
app.include_router(appointments_router)

@app.get("/health", tags=["Health"])
def check_database_connection(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "message": "Database connection successful"}
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable"
        )

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")