# NEXUS AI — образ для запуска бота
FROM python:3.12-slim

# Работаем от непривилегированного пользователя
RUN useradd --create-home --shell /bin/bash nexus

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p /app/data /app/backups && chown -R nexus:nexus /app

USER nexus

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

CMD ["python", "main.py"]
