FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web
COPY evals ./evals

# Run as an unprivileged user. /srv/data holds the SQLite file when DATABASE_URL is not set;
# set DATABASE_URL to a PostgreSQL address to keep data across restarts.
RUN useradd --create-home appuser && mkdir -p /srv/data && chown -R appuser /srv
USER appuser

EXPOSE 8080
# exec: uvicorn replaces the shell, so it receives the stop signal and shuts down cleanly.
CMD ["sh", "-c", "exec uvicorn app.server:app --host 0.0.0.0 --port ${PORT}"]
