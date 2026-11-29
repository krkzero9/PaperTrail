from __future__ import annotations

import logging

import duckdb

import re
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from papertrail.web.deps import settings_dep


def get_settings_origins() -> list[str]:
    return settings_dep().accuse.ui_origins

from papertrail.web import accuse, admin, auth, cases, docs, screening, suspects, clickhouse, jobs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="PaperTrail", version="0.1.0",
              description="Audit Quality Agent: finds who knowingly committed fraud, with evidence.")
# With auth.enabled every route needs a verified session (password + Vonage SMS code); only these stay public.
PUBLIC_PATHS = {"/health", "/auth/status", "/auth/start", "/auth/check", "/auth/logout"}


# Path values (dataset, person / entry / draft / plan / document / node IDs): every one reaches SQL only as a bound
# parameter (dataset names also pass require_dataset); this rejects junk before any handler runs.
BAD_SEGMENT = re.compile(r"[\x00-\x1f\x7f<>\\]|\.\.")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    # JSON API: nothing may load from it; the document viewer route sets its own, stricter CSP
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
DOCS_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
            "frame-ancestors 'none'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    for seg in request.url.path.split("/"):
        seg = unquote(seg)
        if len(seg) > 200 or BAD_SEGMENT.search(seg) or "/" in seg:
            return JSONResponse({"detail": "invalid path value"}, status_code=400)
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if request.url.path in ("/docs", "/redoc") and "Content-Security-Policy" in response.headers:
        response.headers["Content-Security-Policy"] = DOCS_CSP        # Swagger UI needs its own assets
    if request.url.path.startswith("/auth/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def require_login(request: Request, call_next):
    settings = app.dependency_overrides.get(settings_dep, settings_dep)()   # honours test overrides
    if settings.auth.enabled and request.method != "OPTIONS" and request.url.path not in PUBLIC_PATHS \
            and not auth.current_user(request, settings):
        return JSONResponse({"detail": "log in first (password + SMS code)"}, status_code=401)
    return await call_next(request)


# CORS: only the dashboard origin(s) from config (the Vite dev server proxies, so normally same-origin anyway)
app.add_middleware(CORSMiddleware, allow_origins=list(get_settings_origins()), allow_credentials=True,
                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "X-PaperTrail-UI"])

@app.exception_handler(duckdb.CatalogException)
async def _missing_table(request, exc):          # e.g. the books were reloaded: screening tables are gone until Screen runs
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={
        "detail": "This needs tables that are not built yet for this dataset. Run 'Screen the ledger' and 'Rank the suspects' "
                  "on the Pipeline page first (loading the books again clears them)."})


app.include_router(admin.router)
app.include_router(screening.router)
app.include_router(suspects.router)
app.include_router(docs.router)
app.include_router(cases.router)
app.include_router(accuse.router)
app.include_router(auth.router)
app.include_router(clickhouse.router)
app.include_router(jobs.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
