import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from replay.auth import TokenMiddleware
from replay.config import APP_NAME
from replay.logging import setup_logging
from replay.obs.setup import setup_telemetry
from replay.panel import router as panel_router
from replay.routes import close_pool, router

setup_logging()
setup_telemetry("replay-api")

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    close_pool()


app = FastAPI(title=APP_NAME, lifespan=lifespan)

app.add_middleware(TokenMiddleware)
app.include_router(router)
app.include_router(panel_router)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    logger.info("Health check requested")
    return {"status": "ok"}