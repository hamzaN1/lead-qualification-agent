FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY leadflow ./leadflow
RUN pip install .
COPY data ./data
COPY evals/leads.jsonl ./evals/leads.jsonl
RUN useradd --create-home app && mkdir -p /app/state && chown -R app /app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "leadflow.web.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
