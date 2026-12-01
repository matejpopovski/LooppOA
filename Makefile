.PHONY: setup dev-api dev-web build test eval docker

setup:            ## install backend + frontend deps
	cd backend && python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
	cd frontend && npm ci

dev-api:          ## API on :8000 (reads ../.env)
	cd backend && .venv/bin/uvicorn app.main:app --reload --port 8000

dev-web:          ## UI on :3000 talking to the API on :8000
	cd frontend && NEXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev

build:            ## build UI and serve it from the API (single origin, like production)
	cd frontend && npm run build && rm -rf ../backend/static && cp -R out ../backend/static

test:             ## backend test suite (offline; no API key needed)
	cd backend && LLM_PROVIDER=mock .venv/bin/python -m pytest -q

eval:             ## retrieval + guardrail evaluation -> backend/eval/report.json
	cd backend && .venv/bin/python -m eval.retrieval_eval --json eval/report.json

docker:           ## production image
	docker build -t kestrel-support . && docker run --rm -p 8000:8000 --env-file .env kestrel-support
