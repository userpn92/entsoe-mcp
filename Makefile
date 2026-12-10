.PHONY: install test demo

install:
	pip install -e ".[test]"

test:
	pytest -q

demo:
	python scripts/demo.py
