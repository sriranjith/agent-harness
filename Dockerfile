FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src \
    HARNESS_DATABASE_URL=sqlite+aiosqlite:////data/harness.db

WORKDIR /app
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock \
    && mkdir /data && chown 10001:10001 /data
COPY src ./src
USER 10001:10001
EXPOSE 8090
CMD ["uvicorn", "agent_harness.api.app:app", "--host", "0.0.0.0", "--port", "8090"]
