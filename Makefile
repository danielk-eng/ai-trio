.PHONY: run run-companion run-planner run-quiz test install

install:
	pip install -r requirements.txt

run: run-quiz

run-companion:
	python -m apps.companion

run-planner:
	python -m apps.planner

run-quiz:
	python -m apps.quiz

test:
	python -m pytest tests/ -q
