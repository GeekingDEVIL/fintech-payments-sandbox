.PHONY: install run test lint fmt typecheck seed up down openapi

install:
	pip install -e ".[dev]"

run:
	uvicorn app.main:app --reload --port 8000

test:
	pytest --cov --cov-report=term-missing --cov-report=xml

lint:
	ruff check . && ruff format --check .

fmt:
	ruff format . && ruff check --fix .

typecheck:
	mypy app tools

seed:
	python -m app.seed

up:
	docker compose up --build -d

down:
	docker compose down -v

openapi:
	python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))" > docs/openapi.json
