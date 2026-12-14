FROM python:3.12.14-slim-bookworm@sha256:1aaa65a85fda306ffb8b910824d4e93bdce61e212c7e87168123ea3073b41a1a

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src \
    FLWR_TELEMETRY_ENABLED=0 MPLCONFIGDIR=/tmp/matplotlib \
    OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
WORKDIR /app
COPY requirements*.txt ./
RUN python -m pip install --no-cache-dir -r requirements-federated.txt \
    && python -m pip check \
    && python -m pip freeze > /opt/requirements-container-lock.txt
RUN useradd --create-home --uid 10001 sgod \
    && chown sgod:sgod /app
COPY --chown=sgod:sgod src ./src
COPY --chown=sgod:sgod pyproject.toml ./
USER sgod
ENTRYPOINT ["python", "-m", "sgod.federated.entrypoint"]
RUN pip install --no-cache-dir web3 eth-account