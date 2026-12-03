"""Control Tower FastAPI app: UI API, machine API, and the built React app."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.machine.routes import router as machine_router
from app.api.v1.routes import router as v1_router
from app.config import get_settings
from app.services.common import ServiceError


def create_app() -> FastAPI:
    settings = get_settings()  # also refuses dev auth outside local/test
    app = FastAPI(title="CIMB Control Tower", version="0.1.0")

    @app.exception_handler(ServiceError)
    async def _service_error(request: Request, exc: ServiceError):
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "message": exc.message, "errors": exc.errors},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        def plain(e: dict) -> str:
            if e["type"] in {"missing", "string_too_short", "too_short"}:
                return "This is required."
            if e["type"].startswith(("uuid", "enum")):
                return "Choose one of the options."
            return e["msg"]

        errors = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "message": plain(e)}
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "code": "validation",
                "message": "Some fields need attention.",
                "errors": errors,
            },
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.include_router(v1_router)
    app.include_router(machine_router)

    dist = Path(settings.frontend_dist)
    if (dist / "index.html").is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse({"code": "not_found", "message": "not found"}, 404)
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
