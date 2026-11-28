from __future__ import annotations

import logging

from fastapi import FastAPI

from papertrail.web import accuse, admin, auth, cases, docs, screening, suspects

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="PaperTrail", version="0.1.0",
              description="Audit Quality Agent: finds who knowingly committed fraud, with evidence.")
app.include_router(admin.router)
app.include_router(screening.router)
app.include_router(suspects.router)
app.include_router(docs.router)
app.include_router(cases.router)
app.include_router(accuse.router)
app.include_router(auth.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
