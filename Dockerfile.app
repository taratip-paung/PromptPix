FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8080

# --workers 1: in-memory globals (bot_status, dl_progress, mj_status, etc.)
# are not shared across worker processes. Revisit once that state also
# moves to Redis.
CMD ["gunicorn", "--workers", "1", "--bind", "0.0.0.0:8080", "--timeout", "120", "app:app"]
