FROM ghcr.io/astral-sh/uv:0.6.14 AS uv_bin
FROM python:3.13-slim AS runtime

COPY --from=uv_bin /uv /uvx /usr/local/bin/

RUN groupadd --system milewise && useradd --system --gid milewise --create-home milewise
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --default-index https://pypi.org/simple

COPY app/ ./app/
COPY dashboard/ ./dashboard/
COPY samples/ ./samples/

RUN mkdir -p /app/data && chown -R milewise:milewise /app
USER milewise

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

EXPOSE 8080
CMD [".venv/bin/uvicorn", "dashboard.main:app", "--host", "0.0.0.0", "--port", "8080"]
