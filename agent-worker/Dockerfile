# Агент на сервере (этап 2): Claude Code headless + Playwright MCP по CDP к браузеру сессии + помощники.
# Свой Chromium не нужен: контейнер запускается в сетевом пространстве браузера (localhost:9222).
FROM node:20-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip3 install --no-cache-dir --break-system-packages google-api-python-client==2.154.0 google-auth==2.36.0 \
    PyYAML==6.0.2 openpyxl==3.1.5 xlrd==2.0.1
RUN npm install -g --omit=dev @anthropic-ai/claude-code @playwright/mcp && npm cache clean --force
WORKDIR /app
COPY entry.py ops_task.py drive.py table.py nbrk.py /app/
USER 1000
ENV HOME=/home/node OPS_REPO=/arty-ops SESSION_DIR=/session GOOGLE_APPLICATION_CREDENTIALS=/run/gdrive-sa.json
CMD ["python3", "/app/entry.py"]
