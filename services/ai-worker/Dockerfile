FROM python:3.12-slim
WORKDIR /src
COPY pyproject.toml ./
COPY ai_worker ./ai_worker
RUN pip install --no-cache-dir --root-user-action=ignore . && rm -rf /src
RUN useradd --system --uid 10001 worker
USER worker
ENTRYPOINT ["ai-worker"]
CMD ["run"]
