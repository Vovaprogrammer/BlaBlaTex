# Запуск eval-кейсов

Раннер использует публичный API локальной установки BlaBlaTex. Поддерживаются только
`localhost` и loopback: настоящие материалы и токен не отправляются внешним сервисам.
Нужны работающие API, воркер, Redis, PostgreSQL, компилятор и персональный API-токен.
Модель API должна быть настроена для локальной работы. Токен и настройки в репозиторий
не добавляются; файлы `.env` раннер не читает.

Запуск из корня репозитория после установки backend-зависимостей:

```sh
uv run --project backend python -m eval.runner --data-dir "$EVAL_DATA_DIR" \
  --output-dir /путь/вне/репозитория/eval-results --url http://127.0.0.1:8765/api/v1
```

`BLABLATEX_TOKEN` берётся из окружения. `--timeout` задаёт срок ожидания прогона и
отдельно сборки в секундах (по умолчанию 300). Каждый каталог с `case.yaml` и
`materials/` создаёт новый проект; материалы загружаются с сохранением подкаталогов.
Недопустимые сервером форматы не пропускаются: кейс получит ошибку. Каталог результатов
должен быть вне набора данных; JSON и PDF создаются с правами 0600 и не перезаписываются.
Проекты на сервере автоматически не удаляются.

Результат каждого кейса — JSON со `schema_version: 1`: `case_id`, `project_id`,
`run_id`, `run_status`, `build_id`, `build_status`, `pdf_downloaded`, `tokens_in`,
`tokens_out`, `cost`, `compile_calls`, `repair_iterations`, `section_files`, `error`. Идентификаторы,
статусы и токены могут быть `null`, если соответствующий этап или событие недоступны.
`cost` всегда `null`: публичный API не даёт достоверную стоимость отдельного прогона.
`compile_calls` содержит число вызовов компиляции, только если в SSE есть начало и конец
прогона, последовательность его событий не содержит пропусков или повторов и совпадает
с финальным `seq` сообщения. Иначе значение равно `null`. Число вызовов компиляции не
является числом итераций исправления. В отдельном проекте одного кейса `repair_iterations`
считает повторные сборки после ошибки или тайм-аута и хотя бы одной успешной правки.
Результат сборки определяется парой событий build.started и build.finished с одним ID
внутри вызова compile. Несколько правок до сборки дают одну итерацию. Пропуски
и неоднозначная последовательность означают `null`. `section_files` — отображение названия
раздела из кейса в `true`/`false`/`null` по guide и дереву файлов. Наличие файла не
подтверждает его заполненность или присутствие раздела в PDF. `error` — безопасный код
без текста сервера и содержимого материалов; ошибка одного кейса не прекращает остальные.
При ошибке или неуспешной сборке процесс возвращает ненулевой код.

## Отчёт

Сводка по всем JSON-файлам каталога результатов и отдельный чек-лист кейса:

```sh
uv run --project backend python -m eval.report --results-dir /путь/вне/репозитория/eval-results
uv run --project backend python -m eval.report --result /путь/вне/репозитория/eval-results/case-id.json \
  --case "$EVAL_DATA_DIR/case-id/case.yaml"
```

Отчёт может содержать данные из кейсов: сохраняйте его только в закрытом локальном
каталоге. Стоимость и пункты чек-листа не оцениваются
автоматически. Признак файла раздела не доказывает, что раздел заполнен или включён в PDF.

Проверки без сети и настоящих материалов из корня репозитория:

```sh
uv run --project backend ruff check --config backend/pyproject.toml eval/runner.py eval/tests/test_runner.py
uv run --project backend ruff format --check --config backend/pyproject.toml eval/runner.py eval/tests/test_runner.py
uv run --project backend python -m pytest -q eval/tests/test_runner.py
uv run --project backend ruff check --config backend/pyproject.toml eval/report.py eval/tests/test_report.py
uv run --project backend ruff format --check --config backend/pyproject.toml eval/report.py eval/tests/test_report.py
uv run --project backend python -m pytest -q eval/tests/test_report.py
```

Для оценки стоимости в USD добавьте к любой команде отчёта
`--application-costs /путь/к/выгрузке.csv`. Файл UTF-8 с заголовком
`run_id,estimated_usd` содержит одну строку на UUID прогона и сумму с десятичной
точкой из учёта приложения. Используйте отдельную строку для каждого повтора кейса.
Нулевую сумму указывайте только при наличии такой записи. При отсутствии UUID в
выгрузке отчёт покажет «недоступно». Оценка выводится отдельно от поля стоимости
публичного API. Исходные JSON остаются пригодными для повторной сверки.
