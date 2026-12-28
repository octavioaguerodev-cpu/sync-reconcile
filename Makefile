.PHONY: up down logs api demo test lint migrate

up:
	docker compose up --build -d

down:
	docker compose down

down-volumes:
	docker compose down -v

logs:
	docker compose logs -f api

api:
	docker compose up -d db
	DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile alembic upgrade head
	DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile uvicorn app.main:app --reload

migrate:
	alembic upgrade head

demo:
	python scripts/demo.py

test:
	DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_test pytest --cov=app --cov-report=term-missing

lint:
	ruff check app scripts tests
