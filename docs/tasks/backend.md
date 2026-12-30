# Бэкенд и инфраструктура — задачи

**Зона:** `backend/app/core`, модули `auth`, `profiles`, `projects`, `templates`, `materials` (хранение и извлечение текста), `builds`, `chat`, `checks`, `review`; `compiler/`; `docker-compose*.yml`, `Caddyfile`, `.github/workflows/`.
**Перед любой задачей** агент читает `AGENTS.md`, `docs/architecture.md` (разделы из «Контекста») и `docs/tasks/README.md`.

**Граница с зоной ИИ.** Всё, где нет вызова LLM, — здесь: шаблоны, материалы, чат, прогоны, учёт токенов, детерминированные проверки. Зона ИИ пишет то, что вызывает модель: агента, промпты, описание картинок, eval. Встречаются зоны в точках входа агента (B2.1): бэкенд вызывает `run_agent` и `describe_image`, пока их нет — заглушки.

---

## Этап 0 — подготовка

### B0.1 Новый скелет репозитория
**Статус:** сделана — [#1](https://github.com/Vovaprogrammer/BlaBlaTex/pull/1)

**Ветка:** `chore/b0.1-skeleton` · **Зависит от:** — · **Контекст:** 3, 13

Перед началом человек:
1. ставит тег `legacy-v0` на текущий `main` и пушит его;
2. создаёт `develop` от `main`.

**Коммиты:**
1. `chore: remove legacy code (kept in tag legacy-v0)` — удалить старые `backend/`, `frontend/`, `docker-compose.yml`. README — коротко: что за проект, где документация, раздел «Подготовка рабочего места» из `docs/tasks/README.md`.
2. `docs: add agent rules, architecture and task files` — весь пакет документации:
   - `AGENTS.md`, `CLAUDE.md`;
   - `.claude/settings.json`, `.githooks/commit-msg`, `.gitattributes`;
   - `.github/pull_request_template.md`, `.github/workflows/no-ai-attribution.yml`;
   - `docs/`.

   Перед коммитом выполнить `git add .githooks/commit-msg && git update-index --chmod=+x .githooks/commit-msg`, чтобы хук был исполняемым у всех. После коммита — `git config core.hooksPath .githooks`.
3. `chore(backend): uv project with FastAPI app factory and health endpoint` — `backend/pyproject.toml`, `app/main.py` с `create_app()`, `app/core/config.py` (pydantic-settings), `app/core/logging.py` (structlog), `GET /api/v1/health` → `{"status": "ok"}`.
4. `chore(backend): ruff and pytest setup with first test` — правила ruff (включая isort, pyupgrade, bugbear), pytest-asyncio, тест health через `httpx.AsyncClient`.
5. `chore: docker-compose for dev infrastructure` — postgres 17 и redis 7 с healthcheck и volume; `.env.example` со всеми переменными без значений.

**Готово, когда:** на чистой машине (в том числе Windows + Docker Desktop) по README поднимается инфраструктура и проходит `uv run pytest`.
**Не делать:** не переносить старый код «на всякий случай» — он в теге.

### B0.2 CI и правила репозитория
**Статус:** сделана — [#2](https://github.com/Vovaprogrammer/BlaBlaTex/pull/2)

**Ветка:** `ci/b0.2-backend-ci` · **Зависит от:** B0.1

**Коммиты:**
1. `ci(backend): ruff and pytest workflow with postgres service` — запуск на PR в `develop` и `main`, кэш uv.
2. `chore: CODEOWNERS for review routing` — зоны из `docs/tasks/README.md`, GitHub-логины команды. Позже файл удалён: ревью по желанию.

**Вручную, не коммитом:**
- защитить `main` и `develop`: PR обязателен, approve не нужен, запрет force-push;
- сделать обязательными проверки CI, включая `no-ai-attribution`;
- оставить только «Rebase and merge»;
- включить автоудаление веток после merge.

**Готово, когда:**
- PR с ошибкой линтера краснеет и не мёржится;
- PR с коммитом, где есть `Co-Authored-By: Claude`, тоже краснеет.

### B0.3 ADR: архитектура и хостинг
**Статус:** сделана — [#4](https://github.com/Vovaprogrammer/BlaBlaTex/pull/4), [#5](https://github.com/Vovaprogrammer/BlaBlaTex/pull/5)

**Ветка:** `docs/b0.3-adr` · **Зависит от:** B0.1

**Коммиты:**
1. `docs(adr): 0001 modular monolith and tech stack` — коротко: контекст, решение, последствия. Основа — `architecture.md`.
2. `docs(adr): 0003 hosting target` — где разворачиваемся: VPS в РФ, сервер университета или за рубежом. Решение связано с выбором LLM-провайдера в ADR 0002 (A0.1).

---

## Этап 1 — скелет

### B1.0 Контракт API этапа 1 (заглушки) — делается первой
**Статус:** сделана — [#6](https://github.com/Vovaprogrammer/BlaBlaTex/pull/6)

**Ветка:** `feat/b1.0-api-contract` · **Зависит от:** B0.1 · **Контекст:** 9.1, 9.2

Блокирует весь фронт этапа 1.

**Коммиты:**
1. `feat(api): AppError and unified error responses` — `app/core/errors.py`. Обработчики для `AppError`, ошибок валидации и непойманных исключений — всё в формате 9.2.
2. `feat(api): schemas and stub routes for sprint 1 endpoints` — Pydantic-схемы и роуты auth, profile, templates, projects, tree/files, builds. Все отвечают `501`, но схемы запросов и ответов полные.
3. `chore(api): export openapi.json snapshot and CI freshness check` — `app/scripts/export_openapi.py` пишет `backend/openapi.json`; CI падает, если файл устарел.

**Готово, когда:** `openapi.json` в репозитории, `/api/docs` показывает все эндпоинты этапа 1, фронт генерирует из него типы.
**Не делать:** логику — только схемы.

### B1.1 Слой базы данных
**Статус:** сделана — [#8](https://github.com/Vovaprogrammer/BlaBlaTex/pull/8)

**Ветка:** `feat/b1.1-db` · **Зависит от:** B0.1 · **Контекст:** 4, 5

**Коммиты:**
1. `feat(db): async engine, session dependency and settings` — `app/core/db.py`, пул, `get_session`.
2. `feat(db): declarative base with uuid pk, timestamps and alembic` — `Base`, миксины `id`/`created_at`/`updated_at`; Alembic async и автогенерация; соглашение об именах ограничений.
3. `test(db): postgres fixtures with per-test transaction rollback` — отдельная тестовая БД, миграции применяются один раз за сессию тестов.

**Готово, когда:** `alembic upgrade head` проходит на пустой БД; фикстуры работают в CI.

### B1.2 Авторизация и профиль
**Статус:** сделана — [#9](https://github.com/Vovaprogrammer/BlaBlaTex/pull/9)

**Ветка:** `feat/b1.2-auth` · **Зависит от:** B1.0, B1.1 · **Контекст:** 5, 9.1, 9.2

**Коммиты:**
1. `feat(auth): user and session models with migration` — `users`, `sessions` по схеме из раздела 5.
2. `feat(auth): password hashing and session service` — `pwdlib[argon2]`. Токен сессии — 32 случайных байта, в БД хранится sha256. Срок — 30 дней со скользящим продлением.
3. `feat(auth): register, login, logout and me endpoints` — cookie `bbt_session`. При регистрации обязательно `consent: true`, сохраняется `consent_at`. Email приводится к нижнему регистру, пароль — от 8 символов.
4. `feat(auth): CSRF guard for cookie-authenticated unsafe requests` — без `X-CSRF-Protection: 1` → 403.
5. `feat(profile): profile model, migration and GET/PUT /profile` — профиль создаётся пустым при регистрации.

**Готово, когда:** есть тесты на неверный пароль, повторный email (в разном регистре), истёкшую сессию, logout, отсутствие CSRF-заголовка и чтение чужого профиля.
**Не делать:** Supabase, JWT в `localStorage`, `python-jose`, `passlib`.

### B1.3 Проекты и текстовые файлы
**Статус:** сделана — [#10](https://github.com/Vovaprogrammer/BlaBlaTex/pull/10)

**Ветка:** `feat/b1.3-files-api` · **Зависит от:** B1.2 · **Контекст:** 5, 9.1, 9.2, 9.8

**Коммиты:**
1. `feat(projects): project model, migration and CRUD` — зависимость `get_owned_project`: чужой или несуществующий проект → 404.
2. `feat(projects): file model and path validation` — `files` по схеме из раздела 5; `validate_path()` по 9.8 с таблицей тестов на допустимые и запрещённые пути.
3. `feat(projects): tree and text file read/write with optimistic locking` — `GET /tree`, `GET/PUT /files/{path}`. `ETag`/`If-Match` → 412 `file_conflict` с `current_version`; `If-None-Match: *` → 409, если файл уже есть. Промежуточные папки создаются автоматически.
4. `feat(projects): folders, move/rename and delete` — перемещение папки обновляет пути вложенных файлов в одной транзакции; удаление папки рекурсивное.

**Готово, когда:** тесты покрывают пути (`..`, абсолютные, обратные слеши, `latexmkrc`, скрытые), конфликт версий, переименование папки с вложенными, доступ к чужому проекту.
**Не делать:** ревизии (B2.5), бинарные файлы (B2.2).

### B1.4 Сервис компиляции
**Статус:** сделана — [#11](https://github.com/Vovaprogrammer/BlaBlaTex/pull/11)

**Ветка:** `feat/b1.4-compiler` · **Зависит от:** B0.1 · **Контекст:** 6, 9.7

**Коммиты:**
1. `feat(compiler): docker image with pinned TeX Live and Liberation fonts` — `compiler/Dockerfile` на основе `texlive/texlive` с годом в теге, `fonts-liberation2`, пользователь без root, `TEXINPUTS=.:/opt/blablatex/tex//:`.
2. `feat(compiler): POST /compile — tar in, tar out` — маленький сервис (FastAPI или Starlette): распаковать во временную папку, `latexmk -norc ... -no-shell-escape`, упаковать `result.json`, `output.pdf`, `output.log`, `output.synctex.gz`. Таймаут — убивать всю группу процессов.
3. `feat(compiler): sandbox settings in image and compose` — `openin_any=p`, `openout_any=p`; сервис только во внутренней сети; `mem_limit`, `cpus`, `pids_limit`, `read_only` + tmpfs; в окружении нет секретов; `templates/_shared` монтируется в `/opt/blablatex/tex` в dev.
4. `test(compiler): security tests` — каждая атака должна провалиться:
   - `\input{/etc/passwd}` и `\input{../x}`;
   - `\write18` / `\immediate\write18`;
   - файл `.latexmkrc` с Perl-кодом;
   - бесконечный цикл (должен сработать таймаут);
   - чтение `/proc/self/environ`;
   - сетевой запрос.
5. `feat(compiler): check-template entrypoint for templates CI` — `check-template templates/<slug>`: копирует шаблон во временную папку, кладёт `templates/<slug>/meta.sample.tex` как `meta.tex`, собирает и выводит ошибки.

**Готово, когда:** документ с кириллицей, Liberation Serif и `listings` собирается; все тесты атак проходят; T1.4 может использовать `check-template`.
**Не делать:** логику проектов в компиляторе — он ничего не знает о БД.

### B1.5 Сборки
**Статус:** сделана — [#12](https://github.com/Vovaprogrammer/BlaBlaTex/pull/12)

**Ветка:** `feat/b1.5-builds` · **Зависит от:** B1.3, B1.4 · **Контекст:** 5, 6, 9.1, 9.7

**Коммиты:**
1. `feat(core): Storage interface with local disk implementation` — `put(bytes) → sha256`, `get`, `exists`, `delete`, `open_stream`; раскладка по папкам `ab/cd/<sha256>`.
2. `feat(builds): build model and compiler client` — `builds` по схеме из раздела 5; `httpx.AsyncClient` к компилятору с таймаутом.
3. `feat(builds): materialize project and run build` — tar из файлов по правилам раздела 6, вызов компилятора, сохранение артефактов в `Storage`, запись `inputs_hash` и кэш: при совпадении хеша отдаётся прошлая успешная сборка.
4. `feat(builds): LaTeX log parser to structured errors` — формат `-file-line-error`, `! LaTeX Error`, «File `x.sty' not found», `Undefined control sequence`; контекст ±10 строк из исходника. Тесты на 8–10 фикстурах логов.
5. `feat(builds): build endpoints` — `POST /projects/{pid}/builds` (на этапе 1 синхронно), `GET /builds/{bid}`, `/pdf`, `/log`, `GET /projects/{pid}/builds/latest`.

**Готово, когда:** проект собирается в PDF, PDF отдаётся ссылкой с `Content-Type: application/pdf`; ошибки содержат файл и строку; повторная сборка без изменений приходит из кэша.
**Не делать:** очередь (B2.3), base64.

### B1.6 Укрепление этапа 1
**Статус:** сделана — [#13](https://github.com/Vovaprogrammer/BlaBlaTex/pull/13)

**Ветка:** `fix/b1.6-hardening` · **Зависит от:** B1.5 · **Контекст:** 6, 9.1, 9.2, 9.8

Исправления по ревью этапа 1 перед этапом 2.

**Коммиты:**
1. `fix(core): keep SQL parameters and locals out of logs` — `hide_parameters` у движка БД; трейсбеки structlog без локальных переменных (бэкенд и компилятор).
2. `fix(api): reject NUL in JSON text fields` — нулевой символ в профиле, названии и полях проекта → 422, а не 500.
3. `fix(projects): roll back after failed file operation` — ошибка после блокировки проекта завершает транзакцию: долгая сессия (агент) не держит блокировку и соединение.
4. `docs(architecture): materials in build and TeX-safe file names` — в сборку идут материалы, кроме документов; в путях запрещены спецсимволы TeX.
5. `fix(projects): forbid TeX special characters in paths`
6. `feat(builds): send materials except documents to the build`
7. `feat(projects): enforce file types and project size from 9.8` — 415 на тип не из 9.8, 413 на проект больше 200 МБ.
8. `fix(projects): early 401 for file write and nosniff on file read`
9. `test(projects): concurrent writes on separate connections` — гонки на настоящих отдельных соединениях.
10. `test: unique test database per pytest run` — параллельные прогоны не мешают друг другу.
11. `ci: pin uv version and update checkout`
12. `ci(compiler): run backend builds against real compiler`

**Готово, когда:** ошибка базы не выводит в лог значения запроса; NUL в JSON → 422; после ошибки операции с файлом сессия не в транзакции; `\bbtCodeFile{materials/lab.py}` собирается; тесты на гонки проходят; два `uv run pytest` одновременно не мешают друг другу.

### B1.7 Модуль шаблонов
**Статус:** сделана — [#15](https://github.com/Vovaprogrammer/BlaBlaTex/pull/15), [#17](https://github.com/Vovaprogrammer/BlaBlaTex/pull/17), [#19](https://github.com/Vovaprogrammer/BlaBlaTex/pull/19), [#20](https://github.com/Vovaprogrammer/BlaBlaTex/pull/20)

**Ветка:** `feat/b1.7-templates-module` · **Зависит от:** B1.3 · **Контекст:** 7, 9.5, 9.6

Раньше — A1.2. Настоящие шаблоны не нужны: тесты работают на шаблонах-фикстурах в `backend/tests/fixtures/templates/`. Пустая папка `templates/` — не ошибка, `GET /templates` отдаёт пустой список.

**Коммиты:**
1. `docs(architecture): options for select fields in 9.5` — у поля `type: select` есть `options`. В API-схеме `TemplateField` они уже есть, в 9.5 — нет.
2. `feat(templates): TemplateManifest model and JSON Schema export` — Pydantic-модель строго по 9.5. Команда экспорта пишет `templates/_schema/template.schema.json`; CI проверяет свежесть. Это контракт с зоной шаблонов (T1.1).
3. `feat(templates): registry loads and validates templates at startup` — все `templates/*/template.yaml`. Ошибка валидации называет файл и поле. Вызывается в тесте CI.
4. `feat(templates): GET /templates and /templates/{slug}` — отдаются поля, разделы и описание; `ai_rules` наружу не отдаются.
5. `feat(templates): create project from template` — `POST /projects` с `template_slug` копирует файлы шаблона (кроме `template.yaml` и `meta.sample.tex`) через сервис файлов; `kind`, `engine`, `main_file` и `template_version` берутся из манифеста; поля проверяются по манифесту.
6. `feat(templates): meta.tex generation with LaTeX escaping` — макросы по 9.6; пересоздание при изменении профиля или `fields`.

   Тест на экранирование: «Ёлкин-Палкин & Co_1 #2 {x} ~ ^ \ %».

**Готово, когда:** проект создаётся из шаблона-фикстуры с файлами шаблона и `meta.tex` из профиля и полей; неверные поля → 422 с именем поля. Когда появится `mtuci-lab` (T1.3), титульник собирается с данными профиля.
**Не делать:** changesets — создание проекта попадёт в changeset `author=template` в B2.5.

### B1.8 Сгенерированные файлы только для чтения и лимиты полей
**Статус:** сделана — [#23](https://github.com/Vovaprogrammer/BlaBlaTex/pull/23)

**Ветка:** `fix/b1.8-generated-files` · **Зависит от:** B1.7 · **Контекст:** 9.1, 9.2, 9.5, 9.6, 9.8

Замечания из B1.7. Делается до B2.5: с неё файлы проекта пишет агент, а `meta.tex` сейчас защищён только интерфейсом (F1.4). Правка через API пропадает молча — бэкенд перепишет файл при следующем изменении профиля или полей.

**Коммиты:**
1. `docs(architecture): read-only generated files and field value limits` — изменение контракта; `backend/openapi.json` обновляется в этом же коммите, если меняется:
   - 9.6: файлы `role=generated` меняет только бэкенд. Запись, удаление и перенос такого файла (и папки, где он лежит) через API → 403 `forbidden` «Файл создаётся автоматически»;
   - 9.5: длина значений полей проекта — у `string` и `select` до 200 символов (как у полей профиля), у `text` до 10 000. Те же лимиты у `default` и `options` в манифесте;
   - 9.5: уточнить правило `key` — слова из строчных латинских букв через одиночный `_` (так уже проверяет схема).
2. `fix(projects): generated files are read-only through the API` — проверка в сервисе файлов, чтобы её унаследовала `ProjectTools` (B2.5). Пересоздание `meta.tex` бэкендом (`write_generated_file`) работает как раньше.
3. `fix(templates): limit field value length` — значение длиннее лимита → 422 `string_too_long` с ключом поля в `loc`. Лимиты `default` и `options` — в `TemplateManifest`, схема `templates/_schema/template.schema.json` пересобирается.
4. `refactor(templates): registry without builds module` — правило «папка `out/` в корне занята» переезжает к правилам путей в `projects/paths.py`; реестр шаблонов больше не импортирует `builds.service`.

**Готово, когда:** `PUT`, `DELETE` и перенос `meta.tex` → 403, а правка профиля и полей по-прежнему пересоздаёт его; значение поля длиннее лимита → 422 с именем поля; схема шаблона пересобрана и свежая.
**Не делать:** запрет в интерфейсе — это F1.4; коды ошибок `ProjectTools` — B2.1.

---

## Этап 2 — ИИ в чате

### B2.1 ProjectTools и точки входа агента — делается первой на этапе 2
**Статус:** сделана — [#24](https://github.com/Vovaprogrammer/BlaBlaTex/pull/24), [#25](https://github.com/Vovaprogrammer/BlaBlaTex/pull/25)

**Ветка:** `feat/b2.1-project-tools-contract` · **Зависит от:** B1.3, B1.5 · **Контекст:** 8, 9.3, 9.4

Блокирует A2.1 и A2.4. После этой задачи зона ИИ пишет и тестирует агента целиком на фейках — без БД, Redis и воркера.

**Коммиты:**
1. `docs(architecture): agent entry points in 9.4` — что бэкенд передаёт агенту и что получает обратно:
   - `run_agent`: на входе история чата, `ToolContext`, `ProjectTools`, лимит токенов, ключ пользователя (если есть); события `run.delta`, `run.tool_call`, `run.tool_result` агент отправляет через `RunEvents`; об отмене узнаёт по флагу, который проверяет между шагами и во время стрима; на выходе — статус, текст ответа, токены, стоимость, модель, ошибка;
   - `describe_image(data, mime)` → описание и токены (для B2.7).
2. `feat(projects): ProjectTools protocol, ToolContext, ToolError and result types` — строго по 9.4.
3. `test(projects): in-memory FakeProjectTools and RunEvents` — фейки для тестов агента: файлы в памяти, `compile()` возвращает заданный сценарий ошибок; `RunEvents` складывает события в список.

**Готово, когда:** агента можно написать и протестировать против интерфейсов без БД, Redis и воркера.

### B2.2 Бинарные файлы и материалы
**Статус:** сделана — [#27](https://github.com/Vovaprogrammer/BlaBlaTex/pull/27), [#28](https://github.com/Vovaprogrammer/BlaBlaTex/pull/28)

**Ветка:** `feat/b2.2-uploads` · **Зависит от:** B1.5 · **Контекст:** 5, 9.1, 9.8

**Коммиты:**
1. `feat(projects): multipart upload with type and size limits` — `POST /upload`. Текстовые расширения — в `content`, остальное — в `Storage`. MIME определяется по содержимому, а не только по расширению.
2. `feat(projects): download binary files with correct content type` — `GET /files/{path}` отдаёт поток; для SVG — `Content-Security-Policy: sandbox`.
3. `feat(materials): material_text model and extraction status` — при загрузке в `materials/` создаётся запись со статусом `pending`. Само извлечение — задача B2.7.

**Готово, когда:** лимиты 9.8 соблюдаются (тесты на 413 и 415); картинки и код из `materials/` попадают в сборку, документы — нет (раздел 6).

### B2.3 Redis, воркер и асинхронные сборки
**Статус:** сделана — [#29](https://github.com/Vovaprogrammer/BlaBlaTex/pull/29), [#30](https://github.com/Vovaprogrammer/BlaBlaTex/pull/30), [#32](https://github.com/Vovaprogrammer/BlaBlaTex/pull/32)

**Ветка:** `feat/b2.3-worker` · **Зависит от:** B1.5 · **Контекст:** 2, 4

**Коммиты:**
1. `feat(core): redis client and taskiq broker with worker entrypoint` — `app/worker.py`. Задачи регистрируются в `modules/*/tasks.py`.
2. `feat(builds): run builds in worker` — `POST /builds` → `202` + `build_id`; статусы `queued → running → ok|error|timeout`. Зависшие сборки старше 3 минут помечаются `timeout`.
3. `chore: worker service in docker-compose`

**Готово, когда:** HTTP-запрос сборки возвращается сразу; две сборки одного проекта не идут параллельно — новая отменяет ожидающую.

### B2.4 События и SSE
**Статус:** сделана — [#34](https://github.com/Vovaprogrammer/BlaBlaTex/pull/34), [#36](https://github.com/Vovaprogrammer/BlaBlaTex/pull/36), [#37](https://github.com/Vovaprogrammer/BlaBlaTex/pull/37)

**Ветка:** `feat/b2.4-events` · **Зависит от:** B2.3 · **Контекст:** 9.3

**Коммиты:**
1. `feat(core): project event bus on Redis Streams` — `publish(project_id, type, data)`, MAXLEN ≈ 1000. Типы событий — enum по 9.3.
2. `feat(core): SSE endpoint with Last-Event-ID replay and keep-alive`
3. `feat(projects,builds): publish file and build events`

**Готово, когда:** две вкладки видят изменения друг друга; после переподключения приходит пропущенное; тест на replay.

### B2.5 Ревизии, changesets, откат и реальная ProjectTools
**Статус:** сделана — [#39](https://github.com/Vovaprogrammer/BlaBlaTex/pull/39)

**Ветка:** `feat/b2.5-changesets` · **Зависит от:** B1.7, B1.8, B2.1, B2.4 · **Контекст:** 5, 9.1, 9.4

**Коммиты:**
1. `feat(projects): changesets and file revisions with migration` — каждая запись, перемещение и удаление создают ревизию; всё — через сервис файлов. Создание проекта из шаблона (B1.7) — один changeset `author=template`. Версии файлов — сквозные в пределах проекта: файл, созданный заново по старому пути, не начинает снова с 1, и устаревший `If-Match` получает 412 (решение ревью этапа 1; описание `ETag` в 9.1 обновляется отдельным коммитом).
2. `feat(projects): coalesce user autosaves into one changeset` — правки одного пользователя в течение 10 минут без других авторов попадают в один changeset.
3. `feat(projects): changeset diff and revert endpoints` — unified diff по файлам. Откат создаёт новый changeset; если файл менялся после — 409 со списком конфликтующих файлов.
4. `feat(projects): ProjectTools implementation over services` — `read_file` с номерами строк, `edit_file` с проверкой уникальности, `search` через ILIKE по текстовым файлам, `compile` через сервис сборок (ждёт результат, но не дольше таймаута); `list_materials` и `read_material` — из `material_text` (статус, текст, описание); `get_template_guide` — из реестра шаблонов (B1.7); `run_checks` — с B3.5.

**Готово, когда:** тесты одинаково проходят на фейке и на реальной реализации (общий набор контрактных тестов).

### B2.6 Чат и прогоны агента (API)
**Статус:** сделана — [#44](https://github.com/Vovaprogrammer/BlaBlaTex/pull/44)

**Ветка:** `feat/b2.6-chat-api` · **Зависит от:** B2.1, B2.3, B2.4, B2.5 · **Контекст:** 8, 9.1, 9.3, 9.4

Настоящего агента (A2.1) задача не ждёт: до него работает заглушка, и фронт делает чат на настоящем API.

**Коммиты:**
1. `feat(chat): messages and agent_runs models with migration`
2. `feat(chat): post message creates run and enqueues agent job` — `POST /messages` → сообщение пользователя, `agent_runs(queued)`, changeset `author=ai`, задача воркера по `run_id`; `GET /messages` с историей.
3. `feat(chat): agent run job with stub agent` — задача воркера загружает историю чата (последние N сообщений), создаёт `ToolContext(actor="ai", changeset_id=...)` и реальную `ProjectTools`, вызывает `run_agent` (B2.1) и записывает итог в `agent_runs` и сообщение ассистента; события `run.started` и `run.finished` шлёт бэкенд. Пока A2.1 нет — заглушка отвечает «ИИ-агент ещё не подключён» и завершает прогон.
4. `feat(chat): project lock during run and cancel` — блокировка в Redis с TTL; запись файлов пользователем → 423; `POST /runs/{rid}/cancel` взводит флаг отмены для `run_agent` и останавливает прогон не позже чем за 5 с; события `project.locked/unlocked`.

**Готово, когда:** с заглушкой проходит весь цикл «сообщение → прогон → ответ → события»; второй прогон при активном первом → 423; после падения воркера блокировка снимается по TTL; подключение агента из A2.1 — замена одной функции.

### B2.7 Извлечение текста из материалов
**Статус:** сделана — [#45](https://github.com/Vovaprogrammer/BlaBlaTex/pull/45)

**Ветка:** `feat/b2.7-extraction` · **Зависит от:** B2.1, B2.2, B2.3 · **Контекст:** 5, 8, 9.3

Раньше — A1.3 и A2.4, коммит 1.

**Коммиты:**
1. `feat(materials): text extraction for pdf, docx, pptx, xlsx via markitdown` — `extract(path, mime) -> Extracted{text, pages, method}`; маркеры страниц для PDF.
2. `feat(materials): passthrough for code and text, size caps and failures` — текст длиннее лимита обрезается с пометкой; ошибка — понятное сообщение, а не трейсбек.
3. `feat(materials): extraction job on upload and material.ready event` — после загрузки в `materials/` задача воркера заполняет `material_text`: `pending → ready | failed`.
4. `feat(materials): optional screenshot description` — если включено в настройках, для картинок задача вызывает `describe_image` (B2.1, реализация — A2.4) и сохраняет `material_text.description`. Пока реализации нет — описание пропускается.

**Готово, когда:** тесты на маленьких синтетических файлах проходят, реальные методички в репозитории не нужны; после загрузки приходит `material.ready`.

### B2.8 Укрепление этапа 2
**Статус:** сделана — [#47](https://github.com/Vovaprogrammer/BlaBlaTex/pull/47)

**Ветка:** `fix/b2.8-hardening` · **Зависит от:** B2.6, B2.7 · **Контекст:** 8, 9.1, 13

Исправления по итогам этапа 2: то, что мешает сценарию «загрузил материалы → „сделай отчёт" в чате → PDF» работать целиком.

**Коммиты:**
1. `fix(worker): ship templates into worker container` — воркер в Docker не запускается: при старте он читает реестр шаблонов, а папки `templates/` в его контейнере нет. Пока это так, в Docker не работают сборки, прогоны агента и извлечение текста. Шаблоны попадают в контейнер воркера; CI собирает образ и проверяет, что воркер запускается и видит шаблоны.
2. `docs(architecture): latest successful build and waiting for materials` — контракт, вместе с `backend/openapi.json`:
   - 9.1: `GET /projects/{pid}/builds/latest?status=ok` — последняя успешная сборка; такой нет — 404;
   - раздел 8: прежде чем запустить агента, прогон ждёт, пока материалы проекта разберутся (`pending` → `ready | failed`), но не дольше 90 с; дальше агент работает с тем, что готово. Отмена во время ожидания работает как обычно.
3. `feat(builds): latest successful build` — после сборки с ошибкой студент по-прежнему может увидеть прошлый удачный PDF, в том числе после перезагрузки страницы. В интерфейсе это подключает F2.1, коммит 3.
4. `feat(chat): wait for pending materials before agent run` — мастер (F2.5) отправляет «Сделай отчёт» сразу после загрузки. Без ожидания агент получил бы `material_not_ready` на каждый материал, который ещё разбирается.

**Готово, когда:** `docker compose up -d` поднимает воркер без перезапусков, и сборка через API доходит до `ok`; после сборки с ошибкой `?status=ok` отдаёт прошлую успешную; прогон, начатый сразу после загрузки PDF, видит его текст (тест на фейке агента). Новую проверку CI в защиту `develop` добавляет человек.

### B2.9 Сквозная проверка этапа 2
**Статус:** сделана — [#68](https://github.com/Vovaprogrammer/BlaBlaTex/pull/68)

**Ветка:** `fix/b2.9-stage2-walkthrough` · **Зависит от:** B2.8, A2.1, A2.3, F2.1–F2.6, T1.3 · **Контекст:** 13

Этап закрыт, когда его сценарий работает целиком в `develop` (README). Эта задача — пройти сценарий вручную на настоящем стеке и починить то, что сломается. Автотесты сквозного сценария — F3.5.

**Сценарий:** `docker compose up -d`, API и фронт — командами из `AGENTS.md`, настоящий провайдер LLM, чистая база:
1. регистрация и профиль;
2. проект из шаблона `mtuci-lab` через мастер;
3. загрузка материалов: PDF с заданием, код, скриншот;
4. «Сделай отчёт» в чате → агент правит файлы и собирает PDF;
5. карточка правок, diff и откат правок ИИ;
6. сборка с ошибкой → виден прошлый удачный PDF.

**Коммиты** — по одному на каждую найденную поломку: `fix(<модуль>): …` вместе с тестом, который её ловит. Небольшая правка в чужой зоне (фронт, агент, шаблоны) — тоже здесь; большая — отдельная задача в своей зоне.

**Готово, когда:** сценарий проходит от начала до конца два раза подряд на чистой базе; в PR — протокол: шаги, что сломалось и каким коммитом исправлено.

### B2.10 Дисциплина из поля проекта
**Статус:** сделана — [#65](https://github.com/Vovaprogrammer/BlaBlaTex/pull/65)

**Ветка:** `feat/b2.10-discipline-field` · **Зависит от:** B1.7, B1.8 · **Контекст:** 9.4, 9.5, 9.6 · **Нужна до:** T1.3

Шаблон лабораторной `mtuci-lab` один на все предметы (решения в T0.1, `docs/tasks/templates.md`), поэтому дисциплину вводит студент при создании проекта. Сейчас так нельзя:
- `\bbtDiscipline` берётся только из `discipline` в `template.yaml`;
- поле с ключом `discipline` запрещено: из него получается занятый макрос (`RESERVED_MACROS` в `app/modules/templates/manifest.py`).

Генератор `meta.tex` уже ставит значение поля поверх макроса с тем же именем. Мешают только проверка ключа и контракт.

**Коммиты:**
1. `docs(architecture): discipline from a project field` — изменение контракта. Если меняется API-схема, `backend/openapi.json` — в этом же коммите:
   - 9.5: поле с ключом `discipline` разрешено, только если в манифесте нет `discipline`. Если дисциплина задана и там, и полем, — манифест не проходит проверку. Остальные занятые ключи (`group`, `year`, `title_page` и т. п.) по-прежнему запрещены;
   - 9.6: `\bbtDiscipline` берётся из `template.yaml`, а если там её нет — из поля `discipline` проекта;
   - 9.4: `get_template_guide` отдаёт в `discipline` то же значение, что стоит в `\bbtDiscipline`.
2. `feat(templates): allow discipline field when template has none` — проверка в `TemplateManifest` на уровне модели: ей нужно видеть и `discipline`, и `fields`. Ошибка называет поле и причину: «дисциплина задана и в шаблоне, и полем». JSON Schema `templates/_schema/template.schema.json` пересобирается, если меняется. Тесты: без `discipline` и с полем — манифест проходит; с обоими — ошибка; с полем `group` — ошибка, как раньше.
3. `feat(templates): discipline macro and guide from project field`:
   - в `meta.tex` ровно один `\def\bbtDiscipline` — со значением поля, экранированным как остальные поля;
   - правка поля пересоздаёт `meta.tex`, как у любого поля;
   - `get_template_guide` (`templates/service.py`) отдаёт в `discipline` значение поля, если в шаблоне дисциплины нет.

   Тесты — на шаблоне-фикстуре без `discipline` и с полем `discipline`. Значение для проверки экранирования: «Тестирование & отладка».

**Готово, когда:**
- проект из шаблона без `discipline` и с полем «Дисциплина» создаётся;
- в `meta.tex` `\bbtDiscipline` — значение студента, после правки поля — новое;
- агент в `get_template_guide` видит ту же дисциплину;
- шаблон, где дисциплина задана и в манифесте, и полем, не загружается, а ошибка называет файл и поле.

**Не делать:**
- сам шаблон `mtuci-lab` и обязательность поля — T1.3;
- предзаполнение в мастере (F2.5): сейчас оно ищет прошлый проект с той же дисциплиной шаблона, и для шаблона без дисциплины не сработает. Это задача фронтенда.

### B2.11 Ошибки, которые TeX пропустил
**Статус:** сделана — [#63](https://github.com/Vovaprogrammer/BlaBlaTex/pull/63)

**Ветка:** `fix/b2.11-ignored-tex-errors` · **Зависит от:** B1.5 (разбор лога) · **Контекст:** 6, 9.4

Таблица класса `mtuci-report` (`bbttable`, T1.2) набирается через longtable. Когда таблица переходит на следующую страницу, longtable из TeX Live 2025 пишет в лог:

```
./main.tex:155: ignored error: Infinite glue shrinkage found in box being split
```

Эту ошибку движок погасил сам, по просьбе пакета: PDF правильный, сборка успешна. Разбор лога (`app/modules/builds/log_parser.py`) видит формат «файл:строка: …» и записывает её как ошибку. Студент видит ошибку, которую нечем исправить, а агент получает её в результате сборки и может «чинить» таблицу.

**Коммиты:**
1. `fix(builds): skip errors that TeX ignored`:
   - сообщения, которые начинаются с `ignored error:`, не попадают ни в ошибки, ни в предупреждения — в любой форме строки, «файл:строка: …» и «! …»;
   - фикстура — настоящий лог компилятора: выдуманный документ с длинной longtable;
   - тесты: на этой фикстуре ошибок нет; настоящая ошибка рядом с такой строкой по-прежнему находится.

**Готово, когда:** сборка документа с таблицей на две страницы приходит без ошибок и предупреждений; остальные тесты разбора лога проходят без изменений.

---

## Этап 3 — MVP отчётов

### B3.1 Квоты и свой ключ
**Статус:** сделана — [#71](https://github.com/Vovaprogrammer/BlaBlaTex/pull/71)

**Ветка:** `feat/b3.1-quota-byok` · **Зависит от:** B2.6, B2.7 · **Контекст:** 5, 8, 9.1

**Коммиты:**
1. `feat(llm): usage recording per run and per user` — таблица `usage` + миграция по разделу 5; `record_usage(user_id, run_id, tokens_in, tokens_out, cost)`. Вызывается по итогу прогона (B2.6) и описания картинки (B2.7); токены и стоимость приходят от `run_agent` и `describe_image`. Раньше — A1.1, коммит 3.
2. `feat(llm): encrypted user LLM keys and settings endpoints` — Fernet, ключ шифрования из `APP_ENCRYPTION_KEY`; наружу отдаются только `provider` и `last4`; ключ пользователя передаётся в `run_agent`.
3. `feat(llm): daily token quota enforcement and usage endpoint` — проверка перед запуском прогона → 429 `quota_exceeded` с временем сброса; со своим ключом квота не тратится.

### B3.2 Экспорт
**Статус:** сделана — [#72](https://github.com/Vovaprogrammer/BlaBlaTex/pull/72)

**Ветка:** `feat/b3.2-export` · **Зависит от:** B2.2

**Коммиты:**
1. `feat(projects): export sources as zip` — без `materials/`, если не передан `?with_materials=1`.
2. `feat(builds): download PDF with readable filename` — например «ЛР3_Чистяков.pdf», `Content-Disposition` с `filename*` по RFC 5987.

### B3.3 Укрепление безопасности
**Статус:** сделана — [#74](https://github.com/Vovaprogrammer/BlaBlaTex/pull/74)

**Ветка:** `feat/b3.3-hardening` · **Зависит от:** B2.6

**Коммиты:**
1. `feat(core): rate limiting on auth, messages and builds` — счётчики в Redis, ответ 429 `rate_limited`.
2. `feat(core): security headers and production cookie settings`
3. `feat(auth): delete account with all data` — проекты, файлы, `Storage` (если на blob больше никто не ссылается), сессии.

Тесты безопасности компилятора уже идут в CI (`compiler.yml`, с B1.4).

### B3.4 Установка одной командой и пакет для вуза
**Статус:** сделана — [#81](https://github.com/Vovaprogrammer/BlaBlaTex/pull/81)

**Ветка:** `chore/b3.4-install-package` · **Зависит от:** все задачи этапов 1–2 · **Контекст:** 6, 13, ADR 0003

Своего сервера у команды нет (ADR 0003): сервис передаётся вузу — в личный кабинет МТУСИ, на его серверы. Основная часть студентов будет работать через сайт, продвинутые — через MCP со своим агентом; и те и другие — с сервером вуза. На свой компьютер BlaBlaTex ставят единицы:
- команда — для показов;
- E2E-тесты фронта (F3.5);
- участники пилота, если сервера вуза к нему не будет;
- студенты, которые хотят работать без сервера.

Сейчас запуск — это шаги разработчика (uv, миграции, `fastapi dev`, `pnpm dev`) и сборка образов, а образ компилятора весит около 9 ГБ. Задача — чтобы и студент, и администратор вуза ставили BlaBlaTex одной командой из готовых образов, без Python, Node и сборки.

Один и тот же пакет работает в двух режимах, отличаются только настройки:

| | Компьютер студента | Сервер вуза |
|---|---|---|
| Адрес | `http://localhost:<порт>`, открывается только с этого компьютера | домен вуза, HTTPS |
| Кто работает | студент в браузере и его агент через MCP (`BLABLATEX_URL`) | студенты через личный кабинет и через MCP |
| ИИ в чате на сайте | по желанию: ключ в настройках установки или свой ключ на сайте | ключ сервиса, провайдер из РФ (ADR 0003) |
| Бэкапы | не нужны: проект выгружается архивом (B3.2) | ночные, по инструкции |

Через MCP ключ ИИ сервису не нужен: текст пишет агент студента. Для чата на сайте на пилоте нужен платный ключ. У бесплатного тарифа OpenRouter около 50 запросов в день к моделям `:free`, а сами модели бывают перегружены (429). Один «Сделай отчёт» — 8–10 запросов (по проверке этапа 2, PR #68).

**Коммиты:**
1. `ci: publish ready images` — CI собирает и публикует в GitHub Container Registry образы бэкенда (API и воркер — один образ), компилятора и фронта. Репозиторий публичный, скачивание бесплатное. В плане решить:
   - когда публиковать: при мёрже в `main` или по тегу версии;
   - какие теги ставить;
   - нужен ли `arm64` для Mac на Apple Silicon.
2. `chore(deploy): one-command install with docker compose` — compose на готовых образах: postgres, redis, API, воркер, компилятор, Caddy (статика фронта и `/api`).
   - Установка — скачать один файл и выполнить одну команду (или скрипт установки — решить в плане). Пароль базы и ключ шифрования (`APP_ENCRYPTION_KEY`) создаются сами при первом запуске: руками студент ничего не вписывает.
   - Миграции применяются сами. Обновление — одна команда; проекты в томах Docker сохраняются.
   - На компьютере студента порт открыт только на `127.0.0.1`: из сети кафе или общежития сервис не виден.
   - Компилятор — как в разработке: без интернета и без секретов. API и воркеру нужен выход к провайдеру LLM.
   - В каком режиме работает API на компьютере студента — решить в плане: cookie `__Host-` браузер принимает только по HTTPS.
   - Сервер вуза:
     - домен — из настроек, HTTPS Caddy получает сам;
     - заголовки, HSTS и `FORWARDED_ALLOW_IPS` — по разделу 13;
     - поток событий, `GET /builds/{bid}?wait=60`, загрузка до 200 МБ и PDF потоком не обрываются и не буферизуются;
     - ночной бэкап базы и файлов, которые подходят друг к другу (учесть ночную уборку хранилища).
3. `docs: install guides for students and university admins`
   - `docs/install.md` — для студента:
     - поставить Docker Desktop (Windows, macOS, Linux); сколько нужно места на диске — образ компилятора весит около 9 ГБ;
     - одна команда установки;
     - открыть сайт, создать токен, подключить агента — ссылка на `docs/mcp.md` (A4.4);
     - обновить; удалить всё вместе с данными.
   - `docs/deploy.md` — для администраторов вуза:
     - требования к серверу: процессор, память, диск — по замерам;
     - домен и HTTPS или свой прокси вуза;
     - обновление, бэкап и восстановление, смена ключей, логи;
     - исходящий доступ к провайдеру LLM;
     - адрес BlaBlaTex открыт для всех стран (ADR 0003, «Блок по стране»).

**Готово, когда:**
- на чистом компьютере с Docker (в том числе Windows с Docker Desktop) установка — одна команда, и после неё работают сайт (регистрация → проект → PDF) и сценарий из `docs/api.md` по токену на `localhost`;
- обновление на новую версию сохраняет проекты;
- из локальной сети сервис на компьютере студента не открывается;
- режим сервера проверен локально:
  - HTTPS с локальным сертификатом;
  - заголовки раздела 13;
  - подделанный `X-Forwarded-For` не обходит лимит входа;
  - бэкап → чистый стенд → восстановление.

**Не делать:**
- свой публичный сервер и домен;
- вход через учётную запись личного кабинета — это отдельная задача, когда вуз скажет, как устроены учётные записи (вопрос 9.4 в `docs/requirements/questions-for-university.md`);
- облегчать образ компилятора (полный TeX Live, около 9 ГБ): локально ставят единицы, а шаблонам ВКР, статей и презентаций могут понадобиться пакеты, которых нет в урезанном образе.

### B3.5 Проверки v1
**Статус:** сделана — [#80](https://github.com/Vovaprogrammer/BlaBlaTex/pull/80)

**Ветка:** `feat/b3.5-checks` · **Зависит от:** T3.1 (спецификация), B2.5 · **Контекст:** 8, 9.4

Раньше — A3.3, коммит 1. Агент запускает проверки в A3.3.

**Коммиты:**
1. `feat(checks): deterministic checks for lab reports` — по `docs/checks.md`:
   - обязательные разделы не пустые;
   - на каждый рисунок, таблицу и листинг есть ссылка в тексте;
   - у всех есть подписи;
   - нет заглушек вроде «TODO» и «Lorem»;
   - сборка без ошибок.
2. `feat(checks): run_checks in ProjectTools and checks endpoint` — `run_checks` в реальной `ProjectTools`; эндпоинт для интерфейса сначала добавить в 9.1 отдельным коммитом контракта.

**Готово, когда:** на каждую проверку есть тест с примером нарушения из `docs/checks.md`.

### B3.6 Мелочи после проверки этапа 2
**Статус:** сделана — [#73](https://github.com/Vovaprogrammer/BlaBlaTex/pull/73)

**Ветка:** `fix/b3.6-stage2-leftovers` · **Зависит от:** B2.9 · **Контекст:** 9.3, 9.4, 9.7

Находки сквозной проверки этапа 2 (PR #68), которые не чинили в B2.9.

**Коммиты:**
1. `fix(builds): point unclosed environment errors to its file` — если в `sections/conclusion.tex` есть `\begin{itemize}` без `\end`, ошибка «\begin{itemize} on input line 3 ended by \end{document}» ведёт студента на `main.tex:13`, а не в файл раздела. Брать строку из «on input line N» и файл, который был открыт в этот момент (`app/modules/builds/log_parser.py`); тест на таком логе.
2. `fix(chat): mark open tool cards interrupted when run ends` — если прогон упал во время инструмента, карточка («Запись sections/goal.tex») остаётся без результата, в том числе после перезагрузки. При завершении прогона открытые карточки помечать прерванными.
3. `fix(templates): put code on its own line in bbtcode hint` — в `CLASS_MACROS` (`app/modules/templates/service.py`) код стоит в одной строке с `\begin{bbtcode}{…}{…}{…}`, а `listings` эту строку теряет. В шаблоне без правила «код со следующей строки» первая строка кода пропадёт из отчёта.
4. `refactor(worker): import models before tasks` — в `app/worker.py` вызывать `import_models()` до `import_tasks()`.
5. `run_id` в логе `agent_model_failed` — сейчас там только `project_id`, а `run_id` нет в `RunRequest`. Добавить его — изменение контракта 9.4: по `AGENTS.md` сначала спросить человека, потом отдельный коммит `docs(architecture): add run_id to RunRequest` с правкой `architecture.md` (и `backend/openapi.json`, если он меняется), затем `fix(agent): log run_id on model failure`.
6. `fix(dev): close event streams on shutdown` — `fastapi dev` зависает при перезапуске после правки кода, если открыта вкладка проекта: старый процесс без срока ждёт закрытия потока обновлений (SSE), и API перестаёт отвечать. Закрывать потоки при остановке. Касается только разработки.

**Готово, когда:** на каждый пункт есть тест, `uv run pytest` зелёный.

### B3.7 Материалы и проверки по итогам живых прогонов
**Статус:** сделана — [#98](https://github.com/Vovaprogrammer/BlaBlaTex/pull/98)

**Ветка:** `fix/b3.7-materials-checks` · **Зависит от:** B2.7, B3.5, T2.3 · **Контекст:** 5, 6, 9.1, 9.8

Живые прогоны агента в T2.3 (PR #97, «Замечено вне рамок задачи») и issue #92:
- замеры в `.json` и ноутбук `.ipynb` не загружаются — студент переименовывает файл в `.txt`, а вывод ячеек ноутбука ИИ не видит вовсе;
- `number-not-in-materials` предупреждает о каждом округлённом числе: в материалах `0.008508699999993041`, в отчёте «8,51 мс». В одном прогоне таких предупреждений 29, и проверка стала шумом;
- в материалах соседние числа склеиваются: строка CSV `100,7234.3` читается как одно число 100,7234;
- формула шире поля не ловится: лог пишет «Overfull \hbox (…pt too wide) detected at line N», а разбор (`app/modules/builds/log_parser.py`) понимает только «in paragraph» и «in alignment».

**Коммиты:**
1. `docs(architecture): json, notebooks and data files in materials` — изменение контракта, одобрено в #92; вместе с `backend/openapi.json` и `frontend/src/api/schema.d.ts`:
   - 9.8: к разрешённым типам добавляются `.json .jsonl .log .yaml .yml .xml`, код `.asm` и ноутбук `.ipynb`;
   - раздел 5, «Извлечение текста»: новые текстовые типы — как есть; `.ipynb` — ячейки по порядку с выводом, `method` = `notebook`;
   - разделы 6 и 9.1 (экспорт): `.ipynb`, как документы `.pdf .docx .pptx .xlsx`, читает только ИИ — в сборку и в архив без `with_materials=1` он не попадает.
2. `feat(materials): upload json, data files and notebooks`:
   - новые текстовые типы хранятся текстом, как `.csv`;
   - `.ipynb` хранится файлом (до 20 МБ, MIME `application/x-ipynb+json`): в нём картинки графиков, текстом он не уложится в 2 МБ. При загрузке проверяется, что это JSON-объект;
   - разбор ноутбука — в отдельном процессе, как у документов (`app/modules/materials/convert.py`): markdown-ячейки как есть, код — блоками кода, под ячейкой — её вывод (печать, результат, ошибка); картинка из вывода — «[рисунок]»; вывод ячейки длиннее 20 000 символов — начало и конец с пометкой;
   - `file-missing`: ноутбук нельзя вставить в отчёт файлом — подсказка вставить ячейки кода в листинг текстом.

   Тесты: разбор ноутбука; загрузка `.json` и `.ipynb` через `POST /projects/{pid}/upload`, картинка под именем `.ipynb` — 415; после извлечения `read_material` отдаёт текст ноутбука с выводом.
3. `feat(materials): accept json and notebooks in file picker` — фронт: список типов в окне выбора файлов (`frontend/src/features/materials/use-material-upload.ts`) и моки.
4. `fix(checks): accept rounded and rescaled numbers from materials` — `app/modules/checks/`, правило — в `docs/checks.md`:
   - число отчёта найдено, если число из материалов, округлённое до стольких знаков после запятой, сколько их в отчёте, даёт его; в том числе после пересчёта в 1000 и 1 000 000 раз в любую сторону (с, мс, мкс);
   - округление и пересчёт засчитываются, только если в числе отчёта не меньше двух значащих цифр; пересчитываются только дробные числа материалов;
   - в материалах число с порядком (`2.04e-05`) — одно число; запятая между цифрами читается и как дробная часть, и как разделитель столбцов.

   Тесты на вымышленных данных: округлённые и пересчитанные в мс и мкс замеры не дают предупреждения, выдуманные, неверно округлённые и обрезанные — дают. `DERIVED_NUMBERS` в `tests/test_template_examples.py` — по новому правилу.
5. `fix(checks): catch formulas wider than the margin` — разбор лога понимает «detected at line N»; `text-overflow` ставит находку на первую строку формулы, в которую попала строка N. Тест на настоящем компиляторе (`pytest -m compiler`); тест эталонов проверяет вылезание этой проверкой, а не своей регуляркой по логу.
6. `test: share compiler fixture via conftest` — фикстура `compiler` из `test_build_compiler.py`, `test_checks_pdf.py` и `test_template_examples.py` — в `tests/conftest.py`.

**Готово, когда:**
- `.json` и `.ipynb` загружаются через API, и текст ноутбука с выводом виден агенту через `read_material`;
- округлённые до мс числа из замеров не дают предупреждения, а выдуманные дают — тест на вымышленных данных;
- формула шире поля даёт `text-overflow`, тест на настоящем компиляторе;
- `ruff`, `pytest` и `pytest -m compiler` зелёные, эталоны `templates/_examples` проходят.

**Не делать:** расход токенов (A3.5, #93), выбор модели (A0.1), подпись листинга, оторванная от кода, и таблицы без линеек — это класс и правила шаблона, отдельная задача.

### B3.8 План отчёта: контракт, хранение и API
**Статус:** сделана — [#106](https://github.com/Vovaprogrammer/BlaBlaTex/pull/106)

**Ветка:** `feat/b3.8-report-plan-api` · **Зависит от:** B2.6, B2.7 · **Контекст:** 5, 8, 9.1, 9.3, 9.4 · **Нужна до:** A3.1, F3.1

Сейчас в контракте есть только адреса эндпоинтов плана (9.1) и строка про таблицу `report_plans` (раздел 5). Без этой задачи A3.1 пришлось бы самой придумывать контракт, таблицу и API, а F3.1 — ждать A3.1. Здесь бэкенд делает всё, кроме вызова модели, как B2.1 и B2.6 сделали для чата: зона ИИ потом заменяет заглушку и ничего не меняет в контракте.

Решить в плане задачи, через то, что увидит студент:
- как появляется план: отдельной кнопкой или первым ответом на «Сделай отчёт» в чате;
- где студент видит и правит план: карточкой в чате или в отдельной панели.

**Коммиты:**
1. `docs(architecture): report plan contract` — изменение контракта, вместе с `backend/openapi.json`:
   - `ReportPlan` {sections: [{section_id, title, materials: [path], note}], unassigned: [path]}: разделы — из `template.yaml`, материалы — из `materials/`;
   - `PlanOut` {plan, status: draft|confirmed, updated_at}; эндпоинты 9.1 и `GET /projects/{pid}/plan`; ошибки 9.2: во время прогона — `project_locked`, неизвестный раздел или материал — `validation_error`;
   - точка входа `make_plan` в 9.4: на входе материалы, руководство шаблона, история чата и ключ, на выходе `ReportPlan` и `ModelUsage`; в `RunRequest` — поле `plan: ReportPlan | None`;
   - события 9.3, если план создаётся в воркере.
2. `feat(plans): report_plans table and plan API` — модель и миграция; чтение, правка студентом и подтверждение; чужой проект → 404.
3. `feat(plans): plan generation with stub` — план создаётся в воркере, расход идёт в квоту, как у прогона. Заглушка: разделы шаблона по порядку, материалы — в раздел по типу файла, остальное — в `unassigned`. Фейк `make_plan` для тестов зоны ИИ.
4. `feat(chat): confirmed plan starts the report run` — «Подтвердить» создаёт прогон, как `POST /messages`, и передаёт план агенту в `RunRequest.plan`.

**Готово, когда:** F3.1 делается целиком на настоящем API с заглушкой; A3.1 только реализует `make_plan` и пишет промпт; A3.2 получает подтверждённый план в `RunRequest`; `ruff` и `pytest` зелёные.

**Не делать:** вызов модели и промпт плана — A3.1; генерацию по разделам — A3.2; интерфейс — F3.1.

### B3.9 Мелочи после этапа 3
**Статус:** сделана — [#107](https://github.com/Vovaprogrammer/BlaBlaTex/pull/107)

**Ветка:** `fix/b3.9-stage3-leftovers` · **Зависит от:** — · **Контекст:** 9.1, 9.4, 9.7

Найдено в PR этапа 3 и не исправлено («Замечено вне рамок задачи»). Никого не держит.

**Коммиты:**
1. `fix(checks): notice when a code fragment no longer matches the file` — у `\bbtCodeFile[lines=a-b]` после перезагрузки файла строки сдвигаются, а проверка ловит только диапазон за концом файла ([#91](https://github.com/Vovaprogrammer/BlaBlaTex/pull/91)). Как заметить сдвиг — решить в плане задачи.
2. `fix(checks): percents and integer nanoseconds in number check` — `number-not-in-materials` не пересчитывает проценты и целые наносекунды ([#98](https://github.com/Vovaprogrammer/BlaBlaTex/pull/98)); правило — в `docs/checks.md`.
3. `fix(compiler): synctex for text on the line that ends a page` — текст на строке, где страница уходит в печать (`Текст.\newpage`), выпадает из SyncTeX ([#86](https://github.com/Vovaprogrammer/BlaBlaTex/pull/86)).
4. `docs: install and api guides after F4.1` — `docs/install.md:36` (страница токенов уже есть), `docs/api.md:3` (пакета MCP ещё нет), устаревший пример `ai_rules` в `docs/api.md` ([#99](https://github.com/Vovaprogrammer/BlaBlaTex/pull/99), [#102](https://github.com/Vovaprogrammer/BlaBlaTex/pull/102)).

**Не делать:** полный разбор SyncTeX на каждый запрос ([#86](https://github.com/Vovaprogrammer/BlaBlaTex/pull/86)) — пока нагрузка не покажет, что это нужно.

### B3.10 ~~Квота с учётом кеша~~
**Статус:** отменена 2026-11-18

Отменена: задача писалась под платного провайдера, у которого квота берегла деньги. Теперь модель работает на сервере вуза (ADR 0003), и за токены никто не платит. Лимиты прогона и дня подбираются замерами в A3.6 (коммит 5), контракт не меняется. Если на проверке перед передачей (T3.2) один студент будет надолго занимать видеокарту, вернёмся к квоте по нагрузке. Описание ниже — для справки.

**Ветка:** `feat/b3.10-quota-cache` · **Зависит от:** A0.1 (модель и чем вуз её запускает) · **Контекст:** 5, 8, 9.1, 9.4

Из #93. Каждый запрос к модели заново отправляет уже отправленный контекст: 94 % входа прогона — повтор. Дневная квота (B3.1) считает этот вход как новый, и студенту хватает одного отчёта в день.

С 2026-11-17 модель работает на сервере вуза (ADR 0003): за токены никто не платит, ограничение — время видеокарты и очередь студентов. Сервер модели умеет кешировать повторяющееся начало запроса (prefix caching), и такой вход почти не тратит время видеокарты. Делать, когда A0.1 покажет, чем вуз запустит модель и отдаёт ли он число закешированных токенов.

Решить в плане задачи: квота в токенах со скидкой на кешированный вход или другое правило, которое отражает нагрузку на видеокарту. Квота в деньгах при своей модели смысла не имеет.

**Коммиты:**
1. `docs(architecture): cached input in usage` — поле кешированного входа в `ModelUsage` (9.4) и `UsageOut` (9.1). Агент заполняет его в этом же PR (`agent/runner.py`, подсчёт расхода), чтобы зона ИИ ничего не ждала.
2. `feat(llm): quota counts cached input` — учёт и проверка квоты по новому правилу; `LLM_DAILY_TOKEN_LIMIT` — по замерам A3.6.

**Готово, когда:** отчёт из #93 на выбранной модели укладывается в дневную квоту с запасом; учёт кешированного входа покрыт тестами.

---

## Этап 4 — русло 2

### B4.1 Личные токены
**Статус:** сделана — [#70](https://github.com/Vovaprogrammer/BlaBlaTex/pull/70)

**Ветка:** `feat/b4.1-api-tokens` · **Контекст:** 9.1

**Коммиты:**
1. `feat(auth): personal API tokens — create, list, revoke` — формат `bbt_pat_<32 случайных байта в base62>`; показывается один раз; в БД — sha256; `last_used_at`.
2. `feat(auth): bearer token authentication alongside cookie sessions` — без CSRF для bearer; rate limit на токен.

### B4.2 Публичный API для агентов
**Статус:** сделана — [#75](https://github.com/Vovaprogrammer/BlaBlaTex/pull/75)

**Ветка:** `feat/b4.2-public-api`

**Коммиты:**
1. `refactor(api): consistent list responses and pagination`
2. `docs(api): public API guide for MCP and scripts` — авторизация, типичный сценарий, ошибки.

### B4.3 SyncTeX
**Статус:** сделана — [#86](https://github.com/Vovaprogrammer/BlaBlaTex/pull/86)

**Ветка:** `feat/b4.3-synctex` · **Контекст:** 9.1, 9.7

**Коммиты:**
1. `feat(compiler): synctex query endpoint` — `synctex edit` / `synctex view` по сохранённому `output.synctex.gz`.
2. `feat(builds): synctex edit and view endpoints` — page/x/y ↔ path/line.

### B4.4 Исправления по итоговой проверке
**Статус:** сделана — [#233](https://github.com/Vovaprogrammer/BlaBlaTex/pull/233) · [Итоги разбора #143](https://github.com/Vovaprogrammer/BlaBlaTex/issues/143)

Задачи из GitHub Issues с меткой `check` (T3.2, B4.5), а когда будет пилот вуза — и с меткой `pilot`. Каждая — отдельный PR.

### B4.5 Итоговое тестирование и ревью проекта
**Статус:** сделана — [#194](https://github.com/Vovaprogrammer/BlaBlaTex/pull/194) · [Итоги #142](https://github.com/Vovaprogrammer/BlaBlaTex/issues/142#issuecomment-7893661703)

**Ветка:** не нужна — результат в issue и итог команде · **Зависит от:** остальных задач этапов 0–4; с T3.2 — одновременно

Каждая задача тестировалась и ревьюилась в своём PR. Здесь — весь проект перед закрытием этапов 0–4: то, что видно только целиком.

**Тесты:**
- на свежем `develop` зелёные все наборы: бэкенд (`uv run pytest` и `uv run pytest -m compiler`), компилятор с Docker, фронт (`pnpm lint && pnpm typecheck && pnpm test`), e2e (F3.5), сборка шаблонов;
- с 20.12.2026 eval (A2.5) на OpenRouter по 12 обезличенным комплектам T2.4. Проверить сборку, разделы и факты, в том числе по [#94](https://github.com/Vovaprogrammer/BlaBlaTex/issues/94). Сбои и пропуски из-за подтверждённых ограничений провайдера записать поимённо. [Исходную проверку на модели вуза](https://github.com/Vovaprogrammer/BlaBlaTex/blob/818f49cbc2e45f9a288f3a54c41d81e5ad65a883/docs/tasks/backend.md#b45-итоговое-тестирование-и-ревью-проекта) выполнить в A0.1, калибровку нагрузки — в A3.6.
- установка «с нуля», как у студента и у вуза: из выпуска на чистой машине по `docs/install.md` и пакет для сервера по `docs/deploy.md`.

**Ревью** — по зонам: бэкенд, компилятор, фронт, шаблоны, ИИ, MCP:
- ревью кода и безопасности по папке каждой зоны. В Claude Code для этого есть `/code-review <папка>` и `/security-review`. Облачное ревью `/code-review ultra` при необходимости запускает человек;
- нестыковки между зонами: контракт в `architecture.md`, `backend/openapi.json`, типы фронта, инструменты MCP;
- безопасность: чужой проект — 404, пути файлов (9.8), флаги компилятора, ключи и токены не попадают в логи;
- документация совпадает с кодом: `architecture.md`, `docs/install.md`, `docs/deploy.md`, `docs/api.md`, `docs/mcp.md`, тексты для студентов (T3.3).

Находки — в issue по шаблону из T3.2 с меткой `check`: бэкенд — B4.4, фронт — F4.3, шаблоны — T3.4, зона ИИ и MCP — отдельными PR в ней же.

**Готово, когда:** на актуальном `develop` выполнены все доступные наборы тестов и ревью по зонам, пройдены обе чистые установки из пакета кандидата, записаны результаты eval. Независимые блокеры устранены. Для остальных находок указаны issue, владелец и причина переноса. Исключения по независимым проверкам согласует владелец. В #142 приложить итог для команды и руководителя с версиями и доказательствами.

---

## Этап 5 — ВКР

[Сценарии и границы первой версии](../requirements/vkr-product.md) · [Порядок и зависимости](vkr.md). Об изменениях §9 сначала договориться с человеком. Утверждённые изменения контракта внести отдельным коммитом в `docs/architecture.md` и `backend/openapi.json` перед реализацией соответствующей задачи.

### B5.1 Проект ВКР и его данные
**Статус:** сделана — [#151](https://github.com/Vovaprogrammer/BlaBlaTex/pull/151)

**Ветка:** `feat/b5.1-vkr-project` · **Зависит от:** —

**Контекст:** архитектура §4–7, §9.1, §9.2, §9.5, §9.6, §9.8, §12; [бланки и нумерация](../requirements/vkr.md); [мастер и электронная копия](../requirements/vkr-product.md#мастер-бланки-и-электронная-копия).

`kind: vkr` и создание проекта из шаблона уже есть. Начать с проверки `projects`, `templates`, `storage`, генерации `meta.tex`, создания проектов и доступов. В плане согласовать состав типизированных данных ВКР, границу между данными проекта и `template.yaml`, интерфейс для T5.3/F5.1, хранение и выдачу сканов, лимиты и совместимость со старой схемой. Форма задания должна сохраняться как черновик.

**Коммиты после согласования контракта, если он меняется:**

1. `feat(vkr): store thesis project data` — доменные данные и миграция при необходимости, титул, реквизиты и таблица задания, создание и сохранение через штатный поток. Проверить существующие проекты и `meta.tex`.
2. `feat(vkr): manage signed scans and project limits` — хранение, замена и удаление сканов владельцем, согласованные лимиты, доступ и очистка при удалении проекта или аккаунта студента. Подключить минимальный тестовый шаблон для проверки потока до T5.3.

**Готово, когда:** ВКР создаётся с каркасом из тестового шаблона, валидные данные и строки задания сохраняются и подставляются, сканы проходят валидацию и учитываются в лимитах, частичный сбой не оставляет лишних файлов, чужой проект возвращает 404, существующие лабораторные сохраняют прежний сценарий. Тест удаления аккаунта студента проверяет удаление проекта и его сканов. Нумерацию и позиции страниц проверяет T5.3, сборку электронной копии со сканами — B5.2 и T5.6.

**Рамки:** шаблон релиза, руководитель, импорт, библиотека, агент и несколько документов входят в следующие задачи.

### B5.2 Несколько документов в проекте
**Статус:** сделана — [#152](https://github.com/Vovaprogrammer/BlaBlaTex/pull/152)

**Ветка:** `feat/b5.2-vkr-documents` · **Зависит от:** B5.1 · **Контекст:** §5–7, §9.1, §9.7, §12.

**Коммиты:** `feat(builds): build thesis document variants` — независимые сборки записки, электронной копии и презентации с раздаткой, выдача результатов и редактируемого текста доклада; `feat(vkr): initialize defense materials` — опциональный каркас по главам и общим рисункам.

**Готово, когда:** проект без презентации работает самостоятельно, явное создание презентации сохраняет исходники, PDF и статус соответствующей сборки не подменяют результаты записки. При интеграции с T5.2/T5.3 проверяются реальные макеты и сборка электронной копии с заменёнными страницами и сканами на местах отзыва и рецензии. До ответа вуза применяется явно записанный рабочий порядок из T5.1/T5.3.

### B5.3 Оглавление и карта работы
**Статус:** сделана — [#155](https://github.com/Vovaprogrammer/BlaBlaTex/pull/155)

**Ветка:** `feat/b5.3-vkr-outline` · **Зависит от:** B5.1 · **Контекст:** §5, §6, §9.1, §9.4, §12.

**Коммиты:** `feat(vkr): index thesis sections and source ranges` — оглавление, правила извлечения карты, связь главы и диапазонов; `feat(vkr): resolve chapter pages and search` — страницы по сборке и поиск по исходникам с повторным использованием существующего поиска.

**Готово, когда:** сайт, ИИ и MCP получают карту без LLM, поиск и чтение возвращают диапазоны глав, страницы соответствуют конкретному PDF, правки обновляют карту. Совместимость с основным шаблоном проверяется с T5.3.

### B5.4 Библиотека источников
**Статус:** сделана — [#170](https://github.com/Vovaprogrammer/BlaBlaTex/pull/170)

**Ветка:** `feat/b5.4-vkr-sources` · **Зависит от:** B5.1 · **Контекст:** §5, §9.1, §9.2, §9.8, §12.

**Коммиты:** `feat(vkr): store and export project sources` — типизированные записи, происхождение, привязка PDF, стабильные ключи и генерация `.bib`; `feat(vkr): resolve catalog and uploaded sources` — поиск Crossref/OpenAlex, данные по адресу сайта и DOI из PDF. Обрабатывать ограничения и ошибки внешних сервисов, дубли и неполные записи. Для URL контролировать назначения и редиректы.

**Готово, когда:** источники добавляются каждым предусмотренным способом, ручные записи помечены, повторные добавления не плодят дубли, PDF связан только с доступной записью, ссылки и список собираются с T5.3. Сетевые тесты используют подмены ответов.

### B5.5 Предложения ИИ
**Статус:** сделана — [#172](https://github.com/Vovaprogrammer/BlaBlaTex/pull/172)

**Ветка:** `feat/b5.5-vkr-proposals` · **Зависит от:** B5.1 · **Контекст:** §5, §8, §9.1, §9.3, §9.4, §12.

**Коммиты:** `feat(vkr): build proposals in an isolated draft` — базовая ревизия, черновой слой, сборка и отчёт без блокировки редактирования ВКР; `feat(vkr): accept proposal hunks with revision checks` — отдельное принятие и отклонение фрагментов, конфликт «устарел», история и откат.

**Готово, когда:** тестовая модель записывает только в черновой слой, независимые правки студента сохраняются, конфликтующий фрагмент не перезаписывается, черновик не виден в рабочем PDF и отправке. Повторный запрос принятия не применяет фрагмент дважды.

### B5.6 Импорт из Word и вставка текста
**Статус:** сделана — [#174](https://github.com/Vovaprogrammer/BlaBlaTex/pull/174)

**Ветка:** `feat/b5.6-vkr-docx-import` · **Зависит от:** B5.1, B5.4; режим замены использует B5.5 · **Контекст:** §5–7, §9.1, §9.8, §12.

**Коммиты:** `feat(vkr): convert docx in the worker` — изолированный Pandoc, главы, поддерживаемые элементы, материалы и отчёт о потерях; `feat(vkr): apply thesis imports and pasted text` — вся работа, новая глава, дописывание, подтверждаемая замена, вставка, привязка ссылок к библиотеке и запись в историю.

**Готово, когда:** основной перенос работает без LLM, проблемные элементы перечислены, повтор или сбой не портят проект. Вариант «встроить с ИИ» и разбор полей входят в A5.1/A5.2.

### B5.7 Роль преподавателя и привязка
**Статус:** сделана — [#173](https://github.com/Vovaprogrammer/BlaBlaTex/pull/173)

**Ветка:** `feat/b5.7-vkr-supervision` · **Зависит от:** B5.1 · **Контекст:** §4, §5, §9.1, §9.2, §12.

**Коммиты:** `feat(accounts): store supervisor profiles and codes` — роль, профиль, выдача и смена кода; `feat(vkr): link a project to its supervisor` — просмотр профиля, явное подтверждение, список работ и отзыв доступа при отвязке.

**Готово, когда:** у работы максимум один руководитель, одного кода мало для доступа, смена кода сохраняет действующие связи, отвязка сразу отзывает просмотр, черновики владельца скрыты.

### B5.8 Отправки и статусы
**Статус:** сделана — [#175](https://github.com/Vovaprogrammer/BlaBlaTex/pull/175)

**Ветка:** `feat/b5.8-vkr-submissions` · **Зависит от:** B5.2, B5.7; полный отчёт проверки подключается с B5.12 · **Контекст:** §5–6, §9.1, §9.3, §9.7, §12.

**Коммиты:** `feat(vkr): freeze submitted revisions and artifacts` — снимок, PDF, отчёт, отметки глав, сообщение студента к версии и проверка доступа; `feat(vkr): record submission and chapter review` — статусы, принятая и последняя проверенная версии, отдельная отметка новой отправки после принятия, «глава ок» на проверенной редакции.

**Готово, когда:** черновик редактируется независимо, версия неизменяема, сбой сборки и ссылки «??» блокируют отправку, предупреждения доступны в отчёте. Руководитель читает только отправленные версии привязанной работы.

### B5.9 Сравнение версий
**Статус:** сделана — [#176](https://github.com/Vovaprogrammer/BlaBlaTex/pull/176)

**Ветка:** `feat/b5.9-vkr-version-diff` · **Зависит от:** B5.8 · **Контекст:** §5–6, §9.1, §9.7, §12.

**Коммиты:** `feat(vkr): compare submitted chapters` — список и текстовые изменения, произвольная пара версий, база по последней проверенной отправке; `feat(compiler): build thesis diff pdf` — `latexdiff` в изолированном компиляторе с сохранением текстового сравнения при неудаче PDF.

**Готово, когда:** оба участника видят изменения доступных версий, новая правка черновика не меняет diff, модель не участвует в расчёте.

### B5.10 Замечания руководителя
**Статус:** сделана — [#182](https://github.com/Vovaprogrammer/BlaBlaTex/pull/182)

**Ветка:** `feat/b5.10-vkr-comments` · **Зависит от:** B5.5, B5.8 · **Контекст:** §5–6, §9.1–9.3, §12.

**Коммиты:** `feat(vkr): anchor comments to submitted work` — PDF/слайд, глава, работа, связь с текстом и перенос привязки; `feat(vkr): track comment replies and resolution` — формулировки, ответы, принятие предложенного текста, отметка студента, закрытие и повторное открытие, судьба замечаний при удалении аккаунта.

**Готово, когда:** изменения и удаление фрагмента обрабатываются предсказуемо, фраза применяется по подтверждению, исправление можно проверить, замечания сохраняются у студента после отвязки руководителя. Тест удаления аккаунта студента проверяет каскадное удаление замечаний и ответов к работе. Тест удаления аккаунта руководителя проверяет отзыв доступа и сохранение замечаний с пометкой «аккаунт удалён».

### B5.11 Уведомления на сайте
**Статус:** сделана — [#183](https://github.com/Vovaprogrammer/BlaBlaTex/pull/183)

**Ветка:** `feat/b5.11-vkr-notifications` · **Зависит от:** B5.10 · **Контекст:** §5, §9.1, §9.3, §12.

**Коммит:** `feat(vkr): track unread review activity` — индикаторы и счётчики новых версий, замечаний и статусов, отметка просмотра с учётом параллельных событий.

**Готово, когда:** события попадают нужному участнику, прочитанное гасится без потери новых событий, отвязка отзывает доступ.

### B5.12 Проверки ВКР
**Статус:** сделана — [#184](https://github.com/Vovaprogrammer/BlaBlaTex/pull/184)

**Ветка:** `feat/b5.12-vkr-checks` · **Зависит от:** T5.4, B5.3, B5.4 · **Контекст:** §6, §9.1, §9.7, §12; [docs/checks.md](../checks.md).

**Коммиты:** `feat(checks): detect thesis formatting findings` — уровни, переходы и правила из T5.4 поверх общих проверок; `feat(checks): attach thesis checks to a revision` — результаты по версии, граница блокирующих правил и подключение к отправке при готовности B5.8.

**Готово, когда:** детерминированные проверки совпадают со спецификацией, предупреждения не мешают отправке, отчёт открывается для правильного снимка.

### B5.13 Очередь, сохранённые итоги и лимиты ИИ
**Статус:** сделана — [#185](https://github.com/Vovaprogrammer/BlaBlaTex/pull/185)

**Ветка:** `feat/b5.13-vkr-ai-budget` · **Зависит от:** B5.5 · **Контекст:** §8, §9.1, §9.3, §12.

**Коммиты:** `feat(vkr): queue thesis ai jobs with per-user budgets` — очередь, место, учёт запросов по инициатору; `feat(vkr): reuse ai results for unchanged inputs` — сохранение по входным ревизиям, повторные чтения и обновление при изменении.

**Готово, когда:** сводка списывает лимит руководителя, повторный запрос к прежнему содержимому использует сохранённый результат, изменение входа требует нового вычисления. Для интеграции достаточно предварительных настраиваемых лимитов. Их калибровка проводится при итоговой проверке T5.6 по результатам A3.6 и A5.7.
