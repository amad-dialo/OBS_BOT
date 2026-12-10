FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

COPY pyproject.toml ./
COPY obs-bot/requirements.txt ./obs-bot/requirements.txt
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -e ".[zalo]" \
 && pip install --no-cache-dir -r obs-bot/requirements.txt \
 && playwright install chromium

COPY . .

EXPOSE 5050 5001

CMD ["python", "obs-bot/dashboard/app.py"]
