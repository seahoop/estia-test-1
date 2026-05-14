# Eric Du
# 05/13/2026
# Estia GoPro Capture
# FastAPI Application Factory

# This module creates and configures the FastAPI application instance.
# It initialises the SQLite database, attaches CORS middleware, and
# mounts all API routes under the /api prefix.

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from ..db import store
from .routes import router

# Surface open-gopro SDK's own INFO-level messages so every BLE step is visible
logging.getLogger("open_gopro").setLevel(logging.DEBUG)
logging.getLogger("bleak").setLevel(logging.INFO)


# Behavior: Build and return a fully configured FastAPI application.
#           Initialises the database, configures CORS for local dev origins,
#           and mounts the capture router at /api.
#
# Exceptions: No exceptions
#
# Return: Configured FastAPI application instance
#
# Parameters:
#       db_path: Path to the SQLite database file to use (default: estia.db next to package)
def create_app(db_path: Path = store._DEFAULT_DB) -> FastAPI:
    # Ensure all tables exist before serving requests
    store.init_db(db_path)

    app = FastAPI(
        title="Estia Capture API",
        description="Local capture service for GoPro recording sessions",
        version="1.0.0",
    )

    # Allow the local React dev server and Vite dev server origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(router, prefix="/api")

    # Serve the built React frontend — must be mounted after API routes so /api/* wins
    _ui_dist = Path(__file__).parent.parent.parent / "ui" / "dist"
    if _ui_dist.exists():
        app.mount("/", StaticFiles(directory=str(_ui_dist), html=True), name="frontend")

    # Store db_path on app.state so route handlers can retrieve it via request.app.state
    app.state.db_path = db_path

    return app


# Default app instance for uvicorn
app = create_app()
