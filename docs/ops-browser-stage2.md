# Этап 2 — серверный браузер (как включить)

ТЗ: allkey-ops `docs/tz-ops-browser-sessions.md`. Код в ветке `feat/ops-login-sessions`. По умолчанию **выключено**:
пока `OPS_BROWSER_ENABLED` не `true`, задания идут по этапу 1 (Chrome администратора + `/ops-run --watch`).

## Части
- `backend/app/operations/browser.py` — сессии (`ops_browser_sessions`), лимиты, токены, синхронизация с browserd.
- `browserd/` — сервис: контейнер Chromium (Selkies, `linuxserver/chromium` — с 2025 г. образ на Selkies, не KasmVNC) на операцию, экран для iframe,
  запуск воркера только после «Готово», сторож сроков и 30-дневного хранения журналов.
- `agent-worker/` — агент: Claude API + Playwright по CDP, скилл из клона allkey-ops.
- `docker-compose.browser.yml`, `nginx/browser.location.conf`.

## Какие задания идут в серверный браузер
Все три условия: включено; у компании «Запуск: на сервере» (`systems.onec.run_on: server` в client.yaml);
скилл без ЭЦП (`auth_mode: server_browser` в манифесте или нет needs `knp/esf/stat/eds/cabinet`). Остальные — этап 1.

## Необратимые действия
Агент проводит/удаляет/закрывает период только если в манифесте скилла есть `irreversible: [post, delete, close_period]`
(сейчас ни у одного скилла нет — значит только черновики) И человек нажал «Подтвердить».

## Настройки пилота (владелец, 18.12.2026)
- Одна операция на сервере за раз (`OPS_BROWSER_MAX_SESSIONS=1`), сервер 2 ядра / 4 ГБ. Когда подключатся все
  6 сотрудников (≈20–25 операций в день) — сервер 2 ядра / 8 ГБ (+$15/мес) и `OPS_BROWSER_MAX_SESSIONS=2`.
- Модель агента — Sonnet 5.5, effort medium (`OPS_WORKER_MODEL`, `OPS_WORKER_EFFORT` в .env сервера).
  Кредиты Console — $200/мес; ключ API создаётся в той же организации Console, где кредиты; там же месячный лимит.
- Сотрудники (6 человек) пока работают под одной учётной записью artyoffice4@gmail.com (роль staff). Следствия,
  о которых владелец предупреждена: в журнале «кто запустил / вошёл / подтвердил» — общая почта; все видят и
  могут нажимать кнопки в операциях друг друга; лимит запусков общий — поэтому `OPS_STAFF_RUNS_PER_DAY=30`.
  Переход на отдельные записи — без правки кода: завести записи на экране «Доступы».
- Свои операции владелец запускает через Chrome (этап 1, подписка Claude, кредиты API не тратит).

## Что нужно от владельца
1. Решение по серверу: сейчас 4 ГБ RAM, сессия браузера 0,5–1 ГБ + воркер до 0,75 ГБ → не больше 2 одновременно.
2. `/root/ops-worker.env` с `ANTHROPIC_API_KEY=…` (кладёт владелец; в бэкенд и репозиторий не попадает).
3. Лицензии 1С на параллельный вход под `agent`.

## Включение (после решений выше)
```
cd /root/co-founder-reconciliation-tool
openssl rand -hex 32   # → OPS_BROWSERD_TOKEN в .env
echo OPS_BROWSER_ENABLED=true >> .env
mkdir -p /var/lib/ops-browser && chown 1000:1000 /var/lib/ops-browser
docker pull lscr.io/linuxserver/chromium:latest
docker compose -f docker-compose.prod.yml -f docker-compose.browser.yml --profile build-only build agent-worker-image
docker compose -f docker-compose.prod.yml -f docker-compose.browser.yml up -d --build browserd backend
# nginx: вставить nginx/browser.location.conf в server api.allkey.kz, nginx -t && systemctl reload nginx
```
Замер: `curl -H "X-Browserd-Token: …" http://127.0.0.1:8090/stats` во время сессии.

## Не проверено вживую (проверить на пилоте)
Тесты бэкенда покрывают состояния, токены, лимиты, сроки и разделение с этапом 1; совместимость ссылок
бэкенд↔browserd проверена. Реальный контейнер Chromium, трансляция экрана через прокси browserd, фильтр ввода
в режиме наблюдения и работа воркера в 1С — только на сервере, на первом пилоте.
