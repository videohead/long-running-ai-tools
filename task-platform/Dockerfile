FROM python:3.13.11-slim-bookworm

ENV LANGGRAPH_STRICT_MSGPACK=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY task_platform ./task_platform

USER 65532:65532
CMD ["python", "-m", "task_platform.worker"]
