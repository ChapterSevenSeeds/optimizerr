FROM python:3.13-slim AS backend

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src

FROM backend AS openapi-builder

RUN python -u src/main.py openapi > /openapi.json

FROM node:22-slim AS frontend-builder

WORKDIR /frontend

COPY frontend/package*.json ./
RUN npm ci

COPY --from=openapi-builder /openapi.json ./openapi.json
COPY frontend/ ./
RUN npm run generate-api:from-file && npm run build

FROM backend AS runtime

COPY --from=frontend-builder /frontend/dist ./frontend/dist

# The same image runs both modes:
#   server: python -u src/main.py server
#   worker: python -u src/main.py worker
EXPOSE 8080 8081

CMD ["python", "-u", "src/main.py", "server"]
