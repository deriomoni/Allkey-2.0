# Этап 2 — серверный браузер (как включить)

ТЗ: allkey-ops `docs/tz-ops-browser-sessions.md`. Код в ветке `feat/ops-login-sessions`. По умолчанию **выключено**:
пока `OPS_BROWSER_ENABLED` не `true`, задания идут по этапу 1 (Chrome администратора + `/ops-run --watch`).

**Кто куда (владелец, 18.12.2026):** `OPS_BROWSER_STAFF=true` — задания **сотрудников** по всем компаниям
«Запуск: на сервере» идут в серверный браузер (окно на сайте); задания **администратора** — по-прежнему этап 1
(ноутбук), кроме компаний из `OPS_BROWSER_ONLY`. Скиллы с ЭЦП (`needs`: knp, esf, stat, eds, cabinet) — всегда этап 1.
**host1c.kz через Cloudflare WARP (18.12.2026).** host1c.kz не пускает IP сервера (с части дата-центров
открывается, с нашего — нет). На хосте: `cloudflare-warp` в режиме proxy (`warp-cli mode proxy`, порт 40000,
только 127.0.0.1 — SSH и сайт идут напрямую) + `opsb-warp-relay.service` (socat 172.19.0.1:40001 → 127.0.0.1:40000,
только сеть opsb-net). browserd: `OPSB_PROXY_HOSTS=host1c.kz`, `OPSB_PROXY=SOCKS5 172.19.0.1:40001` — PAC в политике
Chromium, через WARP идёт только этот хост. Откат: убрать две переменные, `systemctl disable --now opsb-warp-relay`,
`warp-cli disconnect`, `apt remove cloudflare-warp`, вернуть host1c.kz в `OPS_BROWSER_SKIP_HOSTS`.

`OPS_BROWSER_SKIP_HOSTS` — хосты 1С, которые не пускают IP сервера (18.12.2026: `host1c.kz`; `c01.host1c.kz` доступен):
такие компании — этап 1, пока хостинг не добавит IP сервера в разрешённые. Проверка доступности всех баз — из сети
`opsb-net` (см. историю 18.12.2026: 53 из 145 открывались, host1c.kz — таймаут, buh.uchet.kz без «/» — 404, исправлено).

## Части
- `backend/app/operations/browser.py` — сессии (`ops_browser_sessions`), лимиты, токены, синхронизация с browserd.
- `browserd/` — сервис: контейнер Chromium (Selkies, `linuxserver/chromium` — с 2025 г. образ на Selkies, не KasmVNC) на операцию, экран для iframe,
  запуск воркера только после «Готово», сторож сроков и 30-дневного хранения журналов.
- `agent-worker/` — агент (решение владельца 18.12.2026): **Claude Code headless** с теми же скиллами, что слушатель
  на компьютере (`/ops-run`), Playwright MCP по CDP к браузеру сессии. Свой клон allkey-ops на main
  (`/root/arty-ops-agent`, rw): журнал, `runs.md`, коммит `run: …` и push; после итога бэкенд сам подтягивает main
  на сайт. Помощники `/app/*.py`: `ops_task.py` (ход, пауза/управление человеком, «Подтвердить», потеря входа,
  проверка необратимых), `drive.py` (Диск — только чтение), `table.py` (выписки xlsx/xls/txt), `nbrk.py` (курсы НБ РК).
  Bash — только эти помощники и чтение git; WebFetch/WebSearch запрещены. Предел прогона — 55 мин.
- `docker-compose.browser.yml`, `nginx/browser.location.conf`.

## Развёртывание — ВСЕГДА оба compose-файла
`docker compose -f docker-compose.prod.yml -f docker-compose.browser.yml up -d --build backend` (и `browserd`).
Только с prod-файлом бэкенд потеряет `OPS_BROWSER_*` и сеть `opsb-net` — этап 2 молча выключится.
Образ агента: `… --profile build-only build agent-worker-image`.

## Что лежит на сервере
- `/root/ops-worker.env` — `ANTHROPIC_API_KEY` (владелец; 1000:1000, 600).
- `/root/arty-ops-agent` — клон allkey-ops (main) агента; `/root/arty-ops-agent-ssh` — копия deploy-ключа allkey-ops
  (запись; main не защищён) и known_hosts.
- `/root/ops-gdrive/sa.json` — ключ служебной учётной записи Google (кладёт владелец; нет файла — агент без Диска,
  говорит об этом в итоге). Учётной записи открыть папку «Объекты» на просмотр. Область — `drive.readonly`.
- nginx: `location /browser/` в server api.allkey.kz (бэкап конфига `/root/allkey.kz.conf.before-stage2`).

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

## Проверено вживую на сервере (18.12.2026)
Контейнер Chromium (~400 МБ), трансляция через прокси browserd в браузер, белый список адресов (чужой сайт —
«заблокировано администратором»), режим наблюдения (Selkies viewer: ввод не доходит) и управления (доходит),
одноразовая ссылка + cookie, CDP из контейнера агента. Агент Claude Code + Playwright MCP — дымовой тест на
тестовой сессии (см. журнал коммита). Не проверено: реальная операция в 1С — первый пилот после ключа Диска.
