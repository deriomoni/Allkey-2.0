# Агент-воркер: Playwright подключается к браузеру по CDP (свой Chromium не нужен).
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY worker.py .
USER 1000
CMD ["python", "worker.py"]
