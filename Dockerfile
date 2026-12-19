# Repo-root image so Railway can deploy without a custom Root Directory.
# The same app also builds from moex-fizyur/Dockerfile.
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DATA_DIR=/data \
    MOEX_HOSTED=1 \
    MOEX_ENABLE_LIVE_TRADING=false \
    T_INVEST_EXECUTE=false

COPY moex-fizyur/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY moex-fizyur/app ./app
COPY moex-fizyur/static ./static

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8080'), timeout=4)"

CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
