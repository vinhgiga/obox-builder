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

extract-messages:
    uv run pybabel --quiet extract -F babel.cfg --project Obox --sort-output -o obox/web/locale/messages.pot obox
    uv run pybabel update -i obox/web/locale/messages.pot -d obox/web/locale
