FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
# git — модуль «Операции» коммитит решения в клон allkey-ops (/arty-ops)
RUN apt-get update && apt-get install -y \
    gcc \
    git \
    openssh-client \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && chmod +x /usr/local/bin/docker-entrypoint.sh

# Схема и сиды — один раз до воркеров (app/db_init.py), затем CMD / command из compose
ENTRYPOINT ["docker-entrypoint.sh"]

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
