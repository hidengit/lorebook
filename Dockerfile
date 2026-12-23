FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 FLASK_APP=lorebook
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY lorebook lorebook
USER 1001
CMD ["gunicorn", "-w", "2", "--threads", "3", "--timeout", "120", "--no-control-socket", "-b", "0.0.0.0:8000", "lorebook:create_app()"]
