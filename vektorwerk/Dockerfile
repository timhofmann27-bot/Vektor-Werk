# Vektorwerk als Web-Server (z. B. Hugging Face Space oder eigener Server).
# Bauen:   docker build -t vektorwerk .
# Starten: docker run -p 7860:7860 -e VEKTORWERK_PASSWORD=geheim vektorwerk
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libcairo2 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

RUN useradd -m -u 1000 user
WORKDIR /app
COPY --chown=user pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-hashes -o /tmp/req.txt \
 && uv pip install --system --no-cache -r /tmp/req.txt
COPY --chown=user app ./app

USER user
ENV VEKTORWERK_PROJECTS=/tmp/projekte PORT=7860
EXPOSE 7860
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers"]
