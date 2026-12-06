test:
    uv run pytest

lint:
    uv run ruff check .

typecheck:
    uv run pyright

dev:
    cd examples/polls_project && uv run uvicorn main:app --reload
