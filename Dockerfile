# Single container: built React app served by FastAPI. Deploy to Cloud Run.
FROM node:20-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
WORKDIR /app/backend
ENV PYTHONUNBUFFERED=1 FRONTEND_DIST=/app/frontend/dist DATA_DIR=/tmp/vaaniseva EVAL_DIR=/tmp/vaaniseva-eval PORT=8080
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
# Benchmark task list for the recorder tab; recordings go to EVAL_DIR/audio_human (download them as a zip).
COPY eval/tasks /tmp/vaaniseva-eval/tasks
COPY --from=web /web/dist /app/frontend/dist
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}
