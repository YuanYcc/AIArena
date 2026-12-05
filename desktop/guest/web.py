"""Desktop-only HTTP routes. Server Edition never imports this module."""
import hmac
import os
from pathlib import Path
import subprocess
import tempfile

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.background import BackgroundTask

from arena import api
from .provision import ACTOR

app = FastAPI(title="AI Arena Desktop", lifespan=api.lifespan, docs_url=None, redoc_url=None, openapi_url=None,
              exception_handlers=api.app.exception_handlers.copy())
app.router.routes.extend(api.app.router.routes)
WEB = Path("/opt/ai-arena/web/dist")
BRIDGE = os.environ["ARENA_DESKTOP_BRIDGE"]


@app.middleware("http")
async def require_desktop_bridge(request, next_handler):
    provided = request.headers.get("x-arena-desktop", "")
    if not request.url.path.startswith("/internal/v1/") and not hmac.compare_digest(provided, BRIDGE):
        return JSONResponse({"detail": "Desktop bridge authorization required"}, status_code=403)
    response = await next_handler(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


@app.post("/__desktop/sign-in")
def sign_in(request: Request, response: Response):
    return api.login(request, {"id": ACTOR, "key": os.environ["ARENA_DESKTOP_PASSWORD"],
                               "otp": api.admin.totp(os.environ["ARENA_DESKTOP_TOTP"])}, response)


@app.post("/__desktop/backup")
def backup(request: Request):
    api.origin(request)
    with tempfile.NamedTemporaryFile(prefix="arena-backup-", suffix=".dump", delete=False) as target:
        path = Path(target.name)
        try:
            subprocess.run(["/usr/bin/pg_dump", "--format=custom", "--no-owner", "--no-privileges",
                            os.environ["ARENA_DATABASE_URL"]], stdout=target, stderr=subprocess.DEVNULL,
                           timeout=300, check=True)
        except (OSError, subprocess.SubprocessError):
            path.unlink(missing_ok=True)
            return JSONResponse({"detail": "Database backup failed"}, status_code=503)
    return FileResponse(path, media_type="application/octet-stream", filename="ai-arena-desktop.dump",
                        background=BackgroundTask(path.unlink, missing_ok=True))


@app.get("/{path:path}", include_in_schema=False)
def static(path: str):
    if path.startswith(("api/", "internal/", "__desktop/")):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    asset = (WEB / path).resolve()
    if WEB not in asset.parents and asset != WEB:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if asset.is_file():
        return FileResponse(asset)
    if path.startswith("assets/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    shell = (WEB / "index.html").read_text()
    return HTMLResponse(shell.replace("</head>", '<meta name="arena-edition" content="desktop"></head>', 1))
