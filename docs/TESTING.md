# Проверки A1.1 — LLM-слой

## Бенчмарк A0.1

Из `tools/llm-bench/`, Python 3.12 и uv 0.13.6:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
```

Тесты используют синтетические данные и не вызывают провайдеров.

## Конфигурация и использование

`LLM_PROVIDERS` — JSON-объект `{имя: {base_url, api_key, timeout, models}}`.
В `models` обязательны роли `main`, `fast`, `vision`; каждая содержит `name`,
`input_price` и `output_price` — неотрицательные цены в USD за миллион токенов.
Цены задаются явно; `timeout` — положительное число секунд, по умолчанию 30.
Для роли на OpenRouter можно указать `openrouter_reasoning_max_tokens`, если модель поддерживает
бюджет рассуждения. Например, `"openrouter_reasoning_max_tokens": 1024` внутри `models.main`
передаёт `reasoning.max_tokens` в запросах этой роли. Каждый ответ модели имеет отдельный бюджет.
Вход, ответ и токены рассуждения учитываются в общем лимите прогона и дневной квоте.
[Параметры OpenRouter](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)

Ключ допускается пустым для работы со своим ключом пользователя.

`LLM_DEFAULT_PROVIDER` выбирает имя из объекта, `LLM_FALLBACK_PROVIDER` — необязательный
резерв. После смены окружения перезапустить API/воркер. Без LLM-настроек API продолжает
работать, но `get_model` сообщает о недостающей конфигурации.

`get_model(role, user_key=None)` создаёт свежую модель. Использовать внутри
`async with Agent(get_model("main")) as agent`, чтобы закрыть HTTP-клиенты после прогона.
Резерв вызывается при HTTP 5xx или таймауте; повторы SDK отключены. При 4xx переключения
нет. После начала выдачи потокового ответа резерв не подменяет частичный ответ.
Со своим ключом используется только основной провайдер: ключ не уходит резервному,
расход не переключается на ключ сервиса. Учёт расхода и подключение агента — следующие задачи.

PydanticAI Slim закреплён на 2.66.0; API проверен по установленному пакету и
[официальной документации FallbackModel](https://pydantic.dev/docs/ai/api/models/fallback/).

## A3.6 — повторная отправка материалов

Из `backend/` выполните `uv run --locked pytest -q tests/test_agent_prompts.py tests/test_agent_runner.py`.
Для диагностики на обезличенном комплекте сортировок использовали шаблон `mtuci-lab`,
запрос «Сделай отчёт» и тестовый HTTP-транспорт. Считали байты тел всех запросов до записи разделов.
Сначала агент получал списки файлов и материалов, затем читал три материала и файлы цели,
хода работы и выводов. В последнем запросе модели доступны все восемь результатов инструментов.

| Инструкция и порядок вызовов | Запросы | Байт |
|---|---:|---:|
| `c7312e7`, три материала вместе, разделы по одному | 6 | 333 716 |
| Сокращённая инструкция, тот же порядок | 6 | 314 564 |
| Сокращённая инструкция, все шесть чтений вместе | 3 | 116 548 |

При одинаковом порядке объём уменьшился на 5,74 %. В третьем опыте объединение вызовов
задано тестовым транспортом. Реальная модель выбирает порядок сама. Для приёмки нужен
полный PDF и не более 102 172 токенов за весь прогон при базе 204 345.

## Команды

Из `backend/`, Python 3.12, uv 0.13.6 (локально доступен через `uvx --from uv==0.13.6 uv`):

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest tests/test_llm_config.py tests/test_llm_models.py -q
uv run --locked python -m app.scripts.export_openapi --check
uv run --locked python -m app.scripts.export_template_schema --check
```

Полный набор требует Postgres 17 и Redis 7 из compose, настройки `POSTGRES_*` и
`REDIS_URL`/`REDIS_PORT`. В Linux: `uv run --locked pytest -q -k 'not env_example'`.
Тест чтения `.env.example` исключён; реальные `.env` в проверках не использовались.
Четыре проверки настоящего компилятора исключаются стандартной настройкой pytest.

## Результаты 07.11.2026

- До правок: Ruff и форматирование прошли, 94 профильных теста прошли.
- Коммит настроек: 105 профильных тестов и 1135 тестов в Linux прошли.
- Фабрика: 35 тестов настроек и моделей прошли; вызовы внешних моделей запрещены.
- Настоящий SDK против временного HTTP-стенда на `127.0.0.1`: пять сценариев прошли —
  503 → резерв, тот же сценарий с потоком, таймаут → резерв, 401 без резерва,
  пользовательский ключ + 503 без резерва. Авторизация проверена синтетическими ключами.
- Полная итоговая проверка Linux: **1159 passed, 5 deselected**, 75,20 с;
  Ruff, форматирование и проверки свежести обеих схем прошли.

На macOS полный набор дал 1119 успешных тестов и 16 сбоев извлечения документов:
существующий `resource.setrlimit(RLIMIT_AS, ...)` завершился `ValueError: current limit
exceeds maximum limit`. Извлечение не менялось; в Linux те же проверки прошли с исходным
лимитом памяти. Реальные LLM-провайдеры, их качество, цены и сборка PDF здесь не проверялись.

## A2.5 — сценарная модель для e2e

`LLM_TEST_MODE=scripted` включается только вместе с `APP_ENV=test` на изолированном
тестовом стенде. Модель не вызывает внешние сервисы и последовательно создаёт и
изменяет тестовый файл, затем запускает сборку. Она предназначена для сценария с
шаблоном `mtuci-lab`, а не для работы с пользовательскими материалами. Для `fast` и
`vision` тестовый режим возвращает ошибку и не переключается на провайдера.

Из `backend/` с тестовыми PostgreSQL и Redis:

```sh
uv run --locked ruff check . && uv run --locked ruff format --check .
uv run --locked pytest -q tests/test_agent_scripted.py tests/test_agent_scripted_integration.py tests/test_llm_models.py tests/test_llm_config.py
```

Интеграционный тест использует настоящие API, PostgreSQL и Redis; очередь Taskiq —
в памяти, компилятор и PDF подменены. Проверку настоящего XeLaTeX он не заменяет.

## F3.5 — сквозные тесты Playwright

Понадобятся Docker Compose, Node и pnpm. Тестовый стенд использует Compose-файл
установки с добавлением `deploy/compose.e2e.yaml`. API, воркер, сайт и компилятор
собираются из текущего checkout. Для БД и файлов используются отдельные тома
проекта `blablatex-e2e`. Сайт доступен по адресу `http://127.0.0.1:8765`.

Из корня репозитория запустите стенд:

```sh
docker compose -p blablatex-e2e -f deploy/compose.yaml -f deploy/compose.e2e.yaml up --build --wait --wait-timeout 180
```

Из каталога `frontend/` запустите Playwright:

```sh
pnpm install --frozen-lockfile
pnpm exec playwright install chromium
pnpm test:e2e
```

В Linux для установки браузера вместе с системными библиотеками используйте
`pnpm exec playwright install --with-deps chromium`. Если поменяли порт через
`BBT_PORT`, передайте новый адрес Playwright через `PLAYWRIGHT_BASE_URL`.
API и воркер используют `APP_ENV=test` и `LLM_TEST_MODE=scripted`. Для запуска
не нужны ключи провайдеров. При сбое браузера трассировка и скриншоты сохраняются
в `frontend/test-results/`.

После проверки из корня репозитория остановите стенд. Команда удаляет также
тома с синтетическими данными проекта `blablatex-e2e`:

```sh
docker compose -p blablatex-e2e -f deploy/compose.yaml -f deploy/compose.e2e.yaml down --volumes
```

## A0.1 — сценарии бенчмарка

Из `tools/llm-bench/`: `uv run --locked ruff check .`,
`uv run --locked ruff format --check .`, `uv run --locked pytest -q`.
HTTP в тестах заменяется `httpx.MockTransport`; настоящие комплекты и ключи
не требуются. Команды запуска сценариев и интерпретация метрик — в
`tools/llm-bench/README.md`. Фейковая компиляция не заменяет проверку XeLaTeX.
