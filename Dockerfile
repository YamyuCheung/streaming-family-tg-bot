FROM python:3.12-slim

ARG INSTALL_OCR=0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    BOT_ENV_PATH=/app/config/env \
    BOT_DATA_DIR=/app/data

WORKDIR /app

RUN if [ "$INSTALL_OCR" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends tesseract-ocr python3-pil \
      && rm -rf /var/lib/apt/lists/*; \
    fi

RUN useradd -r -u 1000 -m botuser \
    && mkdir -p /app/config /app/data \
    && chown -R botuser:botuser /app

COPY --chown=botuser:botuser bot.py carpool.py /app/

USER botuser

VOLUME ["/app/data"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD python3 -c "import os, sys; sys.exit(0 if os.path.exists('/proc/1/cmdline') else 1)"

CMD ["python3", "-u", "/app/bot.py"]
