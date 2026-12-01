# ---- 1. build the Next.js UI as static files --------------------------------
FROM node:20-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- 2. Python API that also serves the UI (single origin) --------------------
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FASTEMBED_CACHE_PATH=/models \
    HF_HUB_DISABLE_PROGRESS_BARS=1 \
    PORT=8000
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install -r requirements.txt
COPY backend/app ./app
COPY backend/kb ./kb
# Bake the embedding, BM25 and reranker models into the image: no download at
# boot, no Hugging Face dependency at runtime, faster cold starts.
RUN python -c "from app.config import Settings; from app.rag.store import PolicyStore; PolicyStore(Settings())._load_models()" \
    && chmod -R a+rX /models
# Models are baked in: never reach out to Hugging Face at runtime.
ENV HF_HUB_OFFLINE=1
COPY --from=web /web/out ./static
# Run as an unprivileged user (also what Hugging Face Spaces expects).
RUN useradd -m -u 1000 app && chown -R app /app
USER app
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
