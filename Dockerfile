FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    BOILER_RAG_DB_PATH=/app/var/boiler_inspect_rag.db \
    PORT=8000

WORKDIR /app

RUN mkdir -p /app/var

COPY src ./src
COPY configs ./configs
COPY sample_data ./sample_data
COPY docs ./docs
COPY tests ./tests
COPY README.md pyproject.toml requirements.txt ./

EXPOSE 8000

CMD ["python3", "-m", "boiler_inspect_rag.server", "--host", "0.0.0.0", "--port", "8000"]
