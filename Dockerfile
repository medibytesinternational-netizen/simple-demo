FROM node:20-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=frontend /build/frontend/dist /app/frontend/dist
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# SEC-17: run as an unprivileged user. The code stays owned by root (read-only to the app); the database
# and uploads go to /app/data, the one writable folder. DATABASE_URL / UPLOADS_DIR set in the deployment
# override these defaults; a volume mounted there must be writable by uid 10001.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin medibytes && mkdir -p /app/data/uploads && chown -R medibytes:medibytes /app/data
ENV DATABASE_URL=sqlite:////app/data/medibytes.db UPLOADS_DIR=/app/data/uploads
USER medibytes
# One worker: SQLite and the in-process background tasks are single-process.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
