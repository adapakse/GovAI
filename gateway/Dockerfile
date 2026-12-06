# Budowa wieloetapowa: kompilatory (gcc/g++) tylko w etapie budowania — obraz wykonawczy bez nich
# (~280 MB mniej). Zależności i modele spaCy w środowisku wirtualnym /opt/venv.
FROM python:3.12-slim AS build

RUN apt-get update && apt-get install -y --no-install-recommends gcc g++ \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Modele językowe spaCy — małe wersje (pl, en)
RUN python -m spacy download pl_core_news_sm \
    && python -m spacy download en_core_web_sm \
    && find /opt/venv -name '__pycache__' -type d -prune -exec rm -rf {} +


FROM python:3.12-slim

# Wersja wydania Local Gateway (release-lgw.yml: --build-arg LGW_VERSION=lgw-vX.Y.Z); heartbeat i govai-lgw status
ARG LGW_VERSION=0.1.0
ENV GOVAI_LGW_VERSION=$LGW_VERSION

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY --from=build /opt/venv /opt/venv
COPY . .

# Narzędzie administracyjne Local Gateway (tryb GOVAI_MODE=lgw): docker compose exec lgw govai-lgw status
RUN printf '#!/bin/sh\ncd /app && exec python -m lgw.cli "$@"\n' > /usr/local/bin/govai-lgw \
    && chmod 755 /usr/local/bin/govai-lgw

# Katalog danych Local Gateway (tożsamość, pakiet, outbox) — właściciel appuser, żeby świeży wolumen
# nazwany dostał te uprawnienia; bind-mount z hosta wymaga chown 10001 (docs/local-gateway-install.md).
RUN useradd -m -u 10001 appuser && chown -R appuser:appuser /app \
    && mkdir -p /var/lib/govai && chown appuser:appuser /var/lib/govai && chmod 700 /var/lib/govai
USER appuser

EXPOSE 8001

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001", "--log-level", "info"]
