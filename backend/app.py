"""
DevisionX × Syteq — BIM Clash Inspector (Demo 2).

Upload a real IFC model; the backend computes clashes geometrically (IfcOpenShell),
the 3D viewer highlights them, and Gemini explains/ranks them and drafts RFIs.

In production (Docker/cloud) this same process serves the built React app from
./static, so the whole tool runs as one service on one port. In local dev the
frontend runs on Vite and the static mount simply stays inactive (no ./static).
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from server import router as api_router, init

app = FastAPI(title="DevisionX — BIM Clash Inspector")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.on_event("startup")
def _startup() -> None:
    init()


# ---- serve the built frontend (single-origin production) ----------------
STATIC_DIR = Path(__file__).resolve().parent / "static"

if (STATIC_DIR / "index.html").exists():
    assets = STATIC_DIR / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and STATIC_DIR in candidate.parents and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(STATIC_DIR / "index.html"))
