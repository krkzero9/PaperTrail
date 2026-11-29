# PaperTrail API. Layout inside the image matches the repo: /app/backend (code), /app/data (volume), /app/.env (mounted).
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/backend
COPY pyproject.toml ./
COPY papertrail ./papertrail
COPY config.yaml ./
# duckdb pinned to the version that wrote data/papertrail.duckdb (storage format must match)
RUN pip install --no-cache-dir ".[clickhouse,teamrules]" "duckdb==2.0.1" && useradd -m -u 1000 app && mkdir -p /app/data && chown -R app /app
USER app
EXPOSE 8000
CMD ["uvicorn", "papertrail.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
