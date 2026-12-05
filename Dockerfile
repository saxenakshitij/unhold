FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    CMS_VAR_DIR=/app/var

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY app.py ./
COPY agents ./agents
COPY cms ./cms
COPY crm ./crm
COPY consumer ./consumer
COPY scripts ./scripts

RUN mkdir -p /app/var/recordings /app/var/statements

EXPOSE 8080

# Single worker per Cloud Run container keeps WebSocket live voice + ADK
# in-memory sessions sticky; scale horizontally with Cloud Run --session-affinity.
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
