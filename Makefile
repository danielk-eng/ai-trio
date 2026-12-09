.PHONY: run run-companion run-planner test install

install:
	pip install -r requirements.txt

run: run-companion

run-companion:
	python -m apps.companion

run-planner:
	python -m apps.planner

test:
	python -m pytest tests/ -q
