# Paper annotator website (src/annotate_webapp.py), SAIA backend.
#
#   docker build -t lni-annotator .
#   docker compose up -d          (see docker-compose.yml and DEPLOY.md)
#
# The image contains code + prompts/schema only - no papers, no study data and
# no token. The SAIA token arrives at run time as a Docker secret
# (/run/secrets/saia_token) or not at all (then every user types their own).

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    # listen on all interfaces INSIDE the container; compose decides what is exposed
    WEBAPP_HOST=0.0.0.0 \
    WEBAPP_PORT=8765 \
    # annotate_lni writes its rolling response log under $LNI_DATA_ROOT/logs
    LNI_DATA_ROOT=/tmp/lni

WORKDIR /app

COPY requirements-webapp.txt .
RUN pip install -r requirements-webapp.txt

COPY prompts/ prompts/
COPY src/ src/

# Run as an unprivileged user.
RUN useradd --system --uid 10001 --no-create-home annotator
USER annotator

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4).status == 200 else 1)"

CMD ["python", "src/annotate_webapp.py", "--backend", "saia", "--no_browser", "--no_prompt"]
