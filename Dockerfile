FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock README.md ./
COPY querydoctor ./querydoctor
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"
COPY scripts ./scripts
EXPOSE 8000
CMD ["uvicorn", "querydoctor.api:app", "--host", "0.0.0.0", "--port", "8000"]
