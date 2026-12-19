FROM python:3.13-slim-trixie AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ops/bucket.py ops/

FROM base AS snapshots
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client-17 \
    && rm -rf /var/lib/apt/lists/*
COPY ops/snapshot.py ops/
ENTRYPOINT ["python", "ops/snapshot.py"]
CMD ["save"]

FROM base AS app
RUN useradd --system --uid 10001 --create-home bookshelf \
    && mkdir /app/instance && chown bookshelf /app/instance
COPY bookshelf/ ./bookshelf/
USER bookshelf
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=6s --start-period=30s --retries=3 \
    CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
CMD ["gunicorn", "--bind=0.0.0.0:8000", "--workers=1", "--threads=6", "--timeout=90", "bookshelf:create_app()"]
