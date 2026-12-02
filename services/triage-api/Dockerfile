FROM python:3.12-slim
WORKDIR /src
COPY pyproject.toml ./
COPY triage_api ./triage_api
RUN pip install --no-cache-dir --root-user-action=ignore . && rm -rf /src
RUN useradd --system --uid 10001 api
USER api
EXPOSE 8090
ENTRYPOINT ["triage-api"]
