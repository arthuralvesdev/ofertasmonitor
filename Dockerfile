# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Evita geração de bytecode .pyc e força stdout imediato
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Cria usuário não root para execução segura
RUN groupadd -g 1000 appgroup && \
    useradd -u 1000 -g appgroup -s /bin/bash -m appuser && \
    mkdir -p /data && \
    chown -R appuser:appgroup /data

# Copia e instala dependências do projeto
COPY pyproject.toml .
RUN pip install --upgrade pip && \
    pip install .

# Copia código-fonte e scripts
COPY app/ app/
COPY scripts/ scripts/

RUN chown -R appuser:appgroup /app

USER appuser

VOLUME ["/data"]

CMD ["python", "-m", "app.main"]
