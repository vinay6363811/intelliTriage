.PHONY: help db-up docker-up docker-prod-up docker-down migrate seed seed-demo backend-dev frontend-dev test-backend test-frontend build-frontend

help:
	@echo "IntelliTriage Workspace Commands"
	@echo "  make db-up          - Start PostgreSQL, Prometheus & Alertmanager via Docker Compose"
	@echo "  make docker-up      - Start complete local stack (Postgres, Backend, Frontend, Nginx, Monitoring)"
	@echo "  make docker-prod-up - Start production/pilot stack with TLS Nginx and private Postgres"
	@echo "  make docker-down    - Stop Docker Compose stack"
	@echo "  make migrate        - Apply Alembic database migrations"
	@echo "  make seed           - Seed initial admin user, sample services, rules & dev API key"
	@echo "  make seed-demo      - Seed synthetic demo accounts, incidents, alerts & dependencies"
	@echo "  make backend-dev    - Run FastAPI backend via uv on :8000"
	@echo "  make frontend-dev   - Run React + Vite frontend on :5173"
	@echo "  make test-backend   - Run pytest backend suite"
	@echo "  make test-frontend  - Run Vitest + TypeScript typecheck"
	@echo "  make build-frontend - Build production PWA bundle"

db-up:
	docker compose -f infra/docker-compose.yml up -d postgres prometheus alertmanager

docker-up:
	docker compose -f infra/docker-compose.yml up -d --build

docker-prod-up:
	docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d --build

docker-down:
	docker compose -f infra/docker-compose.yml down

migrate:
	cd backend && uv run alembic upgrade head

seed:
	cd backend && uv run python -m app.cli seed

seed-demo:
	cd backend && uv run python -m app.cli seed-demo

backend-dev:
	cd backend && uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

frontend-dev:
	cd frontend && npm run dev

test-backend:
	cd backend && uv run pytest

test-frontend:
	cd frontend && npm run typecheck && npm run test

build-frontend:
	cd frontend && npm run build
