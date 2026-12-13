FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# "common" is a named build context; see docker-compose.yml.
COPY --from=common pyproject.toml /src/common/
COPY --from=common gateway_common /src/common/gateway_common
COPY requirements.txt .
RUN pip install --no-cache-dir /src/common -r requirements.txt
COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
RUN useradd --no-create-home --uid 10001 appuser
USER 10001
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8001/health/live', timeout=2)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log", "--no-server-header"]
