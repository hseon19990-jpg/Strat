FROM python:3.11-slim

# PostgreSQL محلي مؤقت داخل الحاوية (بدون ذاكرة: يُمسح عند كل تشغيل)
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql postgresql-contrib procps \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .
COPY bot_app ./bot_app
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

CMD ["/app/start.sh"]
