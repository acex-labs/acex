FROM python:3.13-slim

WORKDIR /app

RUN pip install poetry && poetry config virtualenvs.create false

COPY client/ /client/
COPY devkit/ /devkit/
COPY agents/k8s-agent/pyproject.toml agents/k8s-agent/poetry.lock agents/k8s-agent/README.md /app/
RUN poetry install --no-interaction --only main --no-root

COPY agents/k8s-agent/src/ /app/src/
RUN poetry install --no-interaction --only main

ENTRYPOINT ["acex-k8s-agent"]
