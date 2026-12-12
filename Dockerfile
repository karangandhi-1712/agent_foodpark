FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid agent --create-home agent

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY config ./config
COPY pyproject.toml README.md ./

RUN mkdir -p /app/data && chown -R agent:agent /app/data

USER agent

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import pathlib,sys,time; p=pathlib.Path('/app/data/heartbeat'); sys.exit(0 if p.exists() and time.time()-float(p.read_text())<180 else 1)"

CMD ["python", "-m", "app.cli", "run"]
