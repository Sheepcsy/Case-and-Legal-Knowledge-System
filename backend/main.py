from contextlib import closing
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from .db import ROOT, connect
from .case_api import router
from .study_api import router as study_router
from .model import VERSION, EXTRACT_VERSION

app = FastAPI(title="案例库 · 数据处理", version="0.1")
app.include_router(router)
app.include_router(study_router)
static = ROOT / "backend/static"
app.mount("/static", StaticFiles(directory=static, check_dir=False), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(static / "index.html")


@app.get("/health")
def health():
    with closing(connect()) as con:
        counts = {
            name: con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            for name in ("sources", "docs", "cases")
        }
        return {
            "ok": True,
            "catalog_count": con.execute("SELECT count(*) FROM catalog").fetchone()[0]
            if con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='catalog'"
            ).fetchone()
            else None,
            "screen_version": VERSION,
            "extract_version": EXTRACT_VERSION,
            **counts,
        }
