FROM python:3.13.11-slim-bookworm

ENV LANGGRAPH_STRICT_MSGPACK=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY task-platform/requirements.txt task-platform/requirements-dev.txt /tmp/task-platform/
RUN pip install --no-cache-dir -r /tmp/task-platform/requirements-dev.txt

WORKDIR /workspace
USER 65532:65532

ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q", "tests"]