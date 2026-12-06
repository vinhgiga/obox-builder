test:
    uv run pytest

lint:
    uv run ruff check .
    uv run python tools/check_imports.py

typecheck:
    uv run pyright

dev:
    cd examples/polls_project && uv run uvicorn main:app --reload

build-font:
    uv run --script tools/build_font.py
