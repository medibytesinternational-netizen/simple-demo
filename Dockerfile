FROM node:20-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
# The server runs as this user, never as root (see docker-entrypoint.sh).
RUN useradd --system --create-home --uid 10001 app
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=frontend /build/frontend/dist /app/frontend/dist
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod 755 /app/docker-entrypoint.sh && chown -R app:app /app
ENV PYTHONUNBUFFERED=1
# One worker (set in the entrypoint): SQLite and the in-process background tasks are single-process.
CMD ["/app/docker-entrypoint.sh"]
