from __future__ import annotations

import logging

from fastapi import FastAPI

from papertrail.web import admin

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="PaperTrail", version="0.1.0",
              description="Audit Quality Agent: finds who knowingly committed fraud, with evidence.")
app.include_router(admin.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
