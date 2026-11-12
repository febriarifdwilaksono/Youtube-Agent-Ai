# AutoVid AI Agent — single image used by both the dashboard and the worker.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    AUTOVID_DATA_DIR=/app/data

# FFmpeg (with libass for burned captions) + fonts that cover Latin/Indonesian text.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core fonts-noto-core curl tini \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ ./src/
COPY ui/ ./ui/
COPY .streamlit/ ./.streamlit/

# Runs as root inside the container on purpose: on Linux hosts Docker creates the
# bind-mounted ./data folder as root, and a non-root user could not write to it.
RUN mkdir -p /app/data

EXPOSE 8501
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["streamlit", "run", "ui/app.py"]
