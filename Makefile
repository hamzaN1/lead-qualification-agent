.PHONY: install dev test lint demo eval eval-llm docker

install:
	pip install -e ".[dev]"

dev:
	leadflow serve

test:
	pytest -q

lint:
	ruff check . && ruff format --check .

demo:
	leadflow run evals/leads.jsonl

eval:
	python -m evals.run_eval

eval-llm:
	python -m evals.run_eval --extractor openai --drafts

docker:
	docker compose up --build
