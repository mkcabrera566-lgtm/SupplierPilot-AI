from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app.core.config import Settings
from app.core.errors import install_error_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.settings = Settings()
    yield


app = FastAPI(title="SupplierPilot AI", lifespan=lifespan)
install_error_handlers(app)


@app.get("/health/live")
def live():
    return {"status": "live"}


@app.get("/health/ready")
def ready():
    # DB, Redis, storage and revision checks are not implemented yet.
    raise HTTPException(status_code=503, detail="Readiness checks are not implemented")


@app.get("/api/v1/meta")
def meta():
    return {"name": "SupplierPilot AI", "phase": "bootstrap"}
