# Фронтенд — задачи

**Зона:** `frontend/`.
**Перед любой задачей** агент читает `AGENTS.md`, `docs/architecture.md` (разделы 9.1–9.3 и 10 — всегда, остальное по «Контексту») и `docs/tasks/README.md`.

Общие правила зоны:
- Интерфейс простой: центр — чат, слева — дерево, справа — PDF. LaTeX — вкладка, а не главное. Без декоративных градиентов. Светлая и тёмная тема — через токены shadcn.
- Все тексты на русском и понятны студенту без знания LaTeX.
- До готовности эндпоинта работаем на MSW-моках, которые строго соответствуют `backend/openapi.json`.

---

## Этап 0 — подготовка

### F0.1 Скелет фронтенда
**Статус:** сделана — [#18](https://github.com/Vovaprogrammer/BlaBlaTex/pull/18)

**Ветка:** `chore/f0.1-frontend-skeleton` · **Зависит от:** B0.1 · **Контекст:** 3, 10

**Коммиты:**
1. `chore(frontend): vite, react 19 and strict typescript with pnpm`
2. `chore(frontend): tailwind v4 and shadcn/ui with light and dark theme`
3. `chore(frontend): eslint, prettier, vitest and testing-library`
4. `chore(frontend): feature folders, router skeleton and dev proxy to :8000`
5. `ci(frontend): lint, typecheck, test and build workflow`

**Готово, когда:** `pnpm dev` открывает пустой каркас с переключением темы; CI зелёный.

### F0.2 Вайрфреймы (не код)
**Статус:** сделана — [#21](https://github.com/Vovaprogrammer/BlaBlaTex/pull/21)

**Ветка:** `docs/f0.2-wireframes`

Экраны (Miro или Figma):
1. вход и регистрация;
2. профиль;
3. список проектов;
4. мастер нового проекта (тип → шаблон → поля → материалы);
5. рабочее окно (дерево | чат + вкладки | PDF);
6. настройки (ключ ИИ, токены MCP);
7. мобильная раскладка рабочего окна.

Согласовать с командой до начала этапа 1.

**Коммиты:**
1. `docs(design): wireframes v1` — PNG и ссылка в `docs/design/`.

---

## Этап 1 — скелет

### F1.1 Каркас приложения и API-клиент
**Статус:** сделана — [#26](https://github.com/Vovaprogrammer/BlaBlaTex/pull/26), [#31](https://github.com/Vovaprogrammer/BlaBlaTex/pull/31)

**Ветка:** `feat/f1.1-app-shell` · **Зависит от:** B1.0 (`openapi.json`) · **Контекст:** 9.1, 9.2, 10

**Коммиты:**
1. `feat(api): generated types and typed fetch client` — `pnpm gen:api` (`openapi-typescript` → `src/api/schema.d.ts`), клиент `openapi-fetch`. `credentials: 'include'`, заголовок `X-CSRF-Protection: 1` на небезопасных методах; ошибки разбираются по формату 9.2 в класс `ApiError`.
2. `feat(app): query client, error boundary and toasts` — 401 → редирект на вход; остальные ошибки → тост с `message` от сервера.
3. `feat(app): MSW mocks for sprint 1 endpoints` — включаются через `VITE_USE_MOCKS=1`, данные правдоподобные.
4. `feat(app): layout, routes and auth guard` — `/login`, `/register`, `/profile`, `/projects`, `/projects/:id`, `/settings`.

**Готово, когда:** фронт целиком работает на моках; переключение на настоящий API — одной переменной.

### F1.2 Вход, регистрация, профиль
**Статус:** сделана — [#33](https://github.com/Vovaprogrammer/BlaBlaTex/pull/33)

**Ветка:** `feat/f1.2-auth-ui` · **Зависит от:** F1.1

**Коммиты:**
1. `feat(auth): login and register pages with validation` — `react-hook-form` + `zod`; обязательный чекбокс согласия на обработку персональных данных со ссылкой на текст (T3.3, пока заглушка).
2. `feat(auth): session bootstrap via /auth/me and logout`
3. `feat(profile): profile form` — фамилия, имя, отчество, группа, факультет, кафедра. Подсказка: «Эти данные попадут на титульный лист». После регистрации — сразу сюда.

**Готово, когда:** ошибки сервера показываются у нужных полей; после обновления страницы сессия сохраняется.

### F1.3 Проекты
**Статус:** сделана — [#43](https://github.com/Vovaprogrammer/BlaBlaTex/pull/43)

**Ветка:** `feat/f1.3-projects` · **Зависит от:** F1.1

**Коммиты:**
1. `feat(projects): projects list with empty state`
2. `feat(projects): create project dialog with dynamic template fields` — список шаблонов из `GET /templates`. Форма строится по `fields[]` (типы `string|int|text|select`, `required`, `default`).
3. `feat(projects): rename and delete project` — удаление с подтверждением.

**Не делать:** полный мастер с материалами — это F2.5.

### F1.4 Рабочее окно и дерево файлов
**Статус:** сделана — [#35](https://github.com/Vovaprogrammer/BlaBlaTex/pull/35), [#38](https://github.com/Vovaprogrammer/BlaBlaTex/pull/38)

**Ветка:** `feat/f1.4-workspace` · **Зависит от:** F1.1 · **Контекст:** 9.1, 9.8, 10

**Коммиты:**
1. `feat(workspace): three resizable panels with persisted sizes` — `react-resizable-panels`; размеры в `localStorage` (try/catch). Уже 768 px — вкладки «Файлы / Чат / PDF».
2. `feat(workspace): file tree with create, rename, move and delete` — `react-arborist`, drag-and-drop, контекстное меню. Секция «Материалы» — отдельно (пока пустая). `meta.tex` помечен как «создаётся автоматически», только чтение.
3. `feat(workspace): tabs in center panel` — первая вкладка «Чат» (пока заглушка), файлы открываются вкладками и закрываются.

**Готово, когда:** ошибки валидации путей от сервера понятны пользователю, например «Имя не может начинаться с точки».

### F1.5 Редактор
**Статус:** сделана — [#41](https://github.com/Vovaprogrammer/BlaBlaTex/pull/41)

**Ветка:** `feat/f1.5-editor` · **Зависит от:** F1.4

**Коммиты:**
1. `feat(editor): CodeMirror 6 with LaTeX highlighting` — `@uiw/react-codemirror`, режим `stex` из `@codemirror/legacy-modes`, номера строк, поиск, перенос строк.
2. `feat(editor): autosave with debounce and version conflicts` — PUT через 1,5 с после паузы с `If-Match`. На 412 — окно «Файл изменился»: показать diff, выбрать «Взять версию с сервера» или «Оставить мою». Текст пользователя не теряется никогда.
3. `feat(editor): open file at line` — API для перехода к `path:line`; нужен для ошибок сборки и SyncTeX.

**Готово, когда:** файл на 3000 строк редактируется без задержек; тест на сценарий конфликта.

### F1.6 PDF и сборка
**Статус:** сделана — [#42](https://github.com/Vovaprogrammer/BlaBlaTex/pull/42)

**Ветка:** `feat/f1.6-pdf` · **Зависит от:** F1.4 · **Контекст:** 9.1

**Коммиты:**
1. `feat(pdf): react-pdf viewer with lazy pages and zoom` — worker pdf.js настроен для Vite.
2. `feat(pdf): compile button, build status and preserved scroll` — после пересборки остаёмся на той же странице и позиции; скачать PDF.
3. `feat(pdf): build errors list with jump to file and line`

**Готово, когда:** сценарий этапа 1 проходит от начала до конца: регистрация → проект → правка → PDF.

---

## Этап 2 — ИИ в чате

### F2.1 События проекта (SSE)
**Статус:** сделана — [#48](https://github.com/Vovaprogrammer/BlaBlaTex/pull/48), [#50](https://github.com/Vovaprogrammer/BlaBlaTex/pull/50)

**Ветка:** `feat/f2.1-events` · **Зависит от:** B2.4 · **Контекст:** 9.3

**Коммиты:**
1. `feat(events): useProjectEvents hook with reconnect` — `@microsoft/fetch-event-source`, `Last-Event-ID`, экспоненциальная пауза между переподключениями; типы событий — строго по 9.3.
2. `feat(events): invalidate queries on file and build events` — открытый файл без локальных правок обновляется сам; с правками — показывается конфликт (как в F1.5).
3. `feat(pdf): keep last successful PDF after failed build` — если последняя сборка с ошибкой, в окне PDF остаётся прошлый удачный (`GET /projects/{pid}/builds/latest?status=ok`, B2.8), а ошибки показываются рядом. Так и после перезагрузки страницы.

### F2.2 Чат
**Статус:** сделана — [#51](https://github.com/Vovaprogrammer/BlaBlaTex/pull/51)

**Ветка:** `feat/f2.2-chat` · **Зависит от:** F2.1; API — B2.6 (до этого моки) · **Контекст:** 9.1, 9.3

**Коммиты:**
1. `feat(chat): message list with markdown, math and streaming` — `react-markdown` + KaTeX. `run.delta` дописывает текст в текущее сообщение; автопрокрутка, пока пользователь не прокрутил вверх.
2. `feat(chat): composer with attachments and stop button` — файлы, вставленные или перетащенные в поле, загружаются в `materials/`; Enter — отправить, Shift+Enter — новая строка.
3. `feat(chat): history loading and run status` — «Думает…», «Собирает PDF…», ошибка прогона с понятным текстом.

### F2.3 Действия агента: карточки, diff, откат
**Статус:** сделана — [#52](https://github.com/Vovaprogrammer/BlaBlaTex/pull/52)

**Ветка:** `feat/f2.3-agent-actions` · **Зависит от:** F2.2; API — B2.5

**Коммиты:**
1. `feat(chat): tool call cards collapsed by default` — по `run.tool_call`/`run.tool_result`: иконка, `summary`, раскрытие подробностей.
2. `feat(chat): changeset summary card with diff viewer` — «Изменено 2 файла, +24 −3» → окно с `@codemirror/merge` по файлам.
3. `feat(chat): revert changeset with confirmation` — 409 → показать, какие файлы мешают откату.

### F2.4 Материалы
**Статус:** сделана — [#49](https://github.com/Vovaprogrammer/BlaBlaTex/pull/49)

**Ветка:** `feat/f2.4-materials` · **Зависит от:** F1.4; API — B2.2

**Коммиты:**
1. `feat(materials): upload by drag-and-drop into materials section` — прогресс загрузки; ошибки 413 и 415 — понятным текстом с лимитом.
2. `feat(materials): preview for pdf, images, text and code with extraction status` — значок «обрабатывается / готово / ошибка» по `material.ready`.

### F2.5 Мастер нового проекта
**Статус:** сделана — [#53](https://github.com/Vovaprogrammer/BlaBlaTex/pull/53)

**Ветка:** `feat/f2.5-wizard` · **Зависит от:** F1.3, F2.4, F2.2

**Коммиты:**
1. `feat(wizard): steps — type, template, fields, materials` — тип «Лабораторная» доступен, «ВКР / Статья / Презентация» помечены «скоро». Поля предзаполнены из прошлого проекта той же дисциплины, если он есть.
2. `feat(wizard): create project and start first run` — после создания открывается рабочее окно, и в чат уходит заготовленное сообщение «Сделай отчёт по загруженным материалам».

### F2.6 Режим «только чтение» во время работы агента
**Статус:** сделана — [#54](https://github.com/Vovaprogrammer/BlaBlaTex/pull/54)

**Ветка:** `feat/f2.6-run-lock` · **Зависит от:** F2.1, F1.5

**Коммиты:**
1. `feat(workspace): read-only editor and banner while agent is running` — по `project.locked/unlocked` и ответу 423; на баннере кнопка «Остановить».

---

## Этап 3 — MVP

### F3.1 Подтверждение плана отчёта
**Статус:** сделана — [#122](https://github.com/Vovaprogrammer/BlaBlaTex/pull/122)

**Ветка:** `feat/f3.1-plan` · **Зависит от:** B3.8 (API плана с заглушкой; A3.1 потом только заменяет заглушку) · **Контекст:** 8, 9.1

**Коммиты:**
1. `feat(plan): plan view — sections with assigned materials`
2. `feat(plan): edit and confirm plan` — менять порядок, удалять, переназначать материалы; «Подтвердить и написать отчёт». В помощь (`src/features/texts/help.md`, T3.3) — шаг «проверить и подтвердить план».

### F3.2 Настройки: ключ ИИ и использование
**Статус:** сделана — [#83](https://github.com/Vovaprogrammer/BlaBlaTex/pull/83)

**Ветка:** `feat/f3.2-settings-ai` · **Зависит от:** B3.1

**Коммиты:**
1. `feat(settings): own LLM key — add, replace, remove` — ключ отображается как `••••last4`.
2. `feat(settings): usage and quota indicator` — в шапке; при 429 `quota_exceeded` — объяснение и ссылка на настройки ключа.

### F3.3 Экспорт и полировка
**Статус:** сделана — [#82](https://github.com/Vovaprogrammer/BlaBlaTex/pull/82), [#87](https://github.com/Vovaprogrammer/BlaBlaTex/pull/87)

**Ветка:** `feat/f3.3-polish` · **Зависит от:** B3.2

**Коммиты:**
1. `feat(projects): download PDF and sources zip`
2. `feat(ui): empty, loading and error states across screens`
3. `feat(ui): first-run hints in workspace` — 3–4 подсказки, можно закрыть навсегда.

### F3.4 Быстрые действия
**Статус:** сделана — [#147](https://github.com/Vovaprogrammer/BlaBlaTex/pull/147)

**Ветка:** `feat/f3.4-quick-actions` · **Зависит от:** A3.4

**Коммиты:**
1. `feat(chat): quick actions above composer` — это обычные сообщения агенту. Набор лежит в `src/features/chat/quick-actions.ts`, тексты — из A3.4. Действия, которым нужен выбор (например, «Сократи раздел…»), сначала спрашивают раздел.

### F3.5 E2E-тесты
**Статус:** сделана — [#148](https://github.com/Vovaprogrammer/BlaBlaTex/pull/148)

**Ветка:** `test/f3.5-e2e` · **Зависит от:** A2.5, коммит 3 (детерминированная тестовая модель), B3.4

**Коммиты:**
1. `test(e2e): playwright setup against compose stack in test LLM mode`
2. `test(e2e): register → create project → upload → chat → PDF`
3. `ci(e2e): run e2e on PR to main`

### F3.6 Правка данных работы
**Статус:** сделана — [#88](https://github.com/Vovaprogrammer/BlaBlaTex/pull/88)

**Ветка:** `feat/f3.6-edit-work-data` · **Зависит от:** F2.5, F2.6 · **Контекст:** 9.1, 9.2, 9.6

Сейчас данные работы (поля шаблона: дисциплина, номер, тема, вариант, преподаватель, вид работы) вводятся только в мастере. Ошибся в варианте — остаётся удалить проект вместе с отчётом. В меню «Действия с проектом «…»» (карточка в списке и шапка рабочего окна, `src/features/projects/project-actions.tsx`) пока только «Переименовать» и «Удалить».

Бэкенд готов, контракт не меняется: `PATCH /api/v1/projects/{pid}` принимает `{fields}` — поля заменяются целиком и проверяются по шаблону проекта, `meta.tex` пересоздаётся в той же транзакции, вкладкам уходит `file.changed`. Во время прогона агента — 423 `project_locked` (`backend/app/modules/templates/service.py` `update_project`, тест `backend/tests/test_meta.py::test_fields_change_rewrites_meta`).

**Коммиты:**
1. `refactor(wizard): extract template fields form` — поля шага «Данные» мастера (подписи, подсказки `templateFieldHint`, ошибки под полями), их проверка, начальные значения и разбор ошибок 422 с `loc: ['body', 'fields', key]` выносятся из `create-project.tsx` в общие модули `src/features/projects/`. Мастер ведёт себя как раньше, его тесты проходят без правок.
2. `feat(projects): edit work data from project menu` — пункт «Данные работы» открывает диалог с той же формой. Поля — из `GET /api/v1/templates/{slug}`, начальные значения — текущие `fields` проекта. Сохранение — `PATCH` с `fields` через сгенерированный клиент и TanStack Query; после успеха обновляются проект (рабочее окно и карточка в списке) и открытый в редакторе `meta.tex`, даже если события не подключены. Студенту подсказка: титульный лист изменится после «Собрать PDF». Пока работает помощник, пункт недоступен; если блокировка ещё не известна (например, в списке проектов), показывается `message` из ответа 423. Тесты (vitest + Testing Library + MSW): успешная правка варианта, ошибка проверки под полем, блокировка во время прогона.

**Готово, когда:** в живом приложении студент меняет вариант 7 на 8 через меню, жмёт «Собрать PDF» — и на титульном листе «Вариант 8»; ошибки проверки видны под полями, введённое не теряется; `pnpm lint && pnpm typecheck && pnpm test` зелёные.

**Не делать:** не менять контракт и бэкенд; не копировать форму мастера — переиспользовать; название проекта в этом диалоге не менять (для него есть «Переименовать»).

### F3.7 Мелочи мастера
**Статус:** сделана — [#89](https://github.com/Vovaprogrammer/BlaBlaTex/pull/89)

**Ветка:** `fix/f3.7-wizard-polish` · **Зависит от:** F2.5

Находки сквозной проверки этапа 2 (PR #68). В мастере нового проекта (`src/features/projects/create-project.tsx`) обязательное поле «Название проекта» идёт без звёздочки, а остальные обязательные поля — со звёздочкой: студент не понимает, что его нельзя оставить пустым. На шаге 2 написано «Выберите шаблон для своей дисциплины», хотя шаблон `mtuci-lab` один на все дисциплины, а дисциплину вводят на шаге 3.

**Коммиты:**
1. `fix(wizard): mark project name required and fix template hint` — звёздочка у «Названия проекта», на шаге 2 — текст без привязки к дисциплине; тесты.

**Готово, когда:** звёздочка и текст исправлены, есть тесты, `corepack pnpm lint && corepack pnpm typecheck && corepack pnpm test` зелёные.

### F3.8 Проверки отчёта на сайте и мелочи экспорта
**Статус:** сделана — [#125](https://github.com/Vovaprogrammer/BlaBlaTex/pull/125)

**Ветка:** `feat/f3.8-checks-panel` · **Зависит от:** B3.5, F3.3 · **Контекст:** 9.1, 9.4

Бэкенд проверок готов (B3.5: `POST /projects/{pid}/checks?wait`, ответ `CheckResult`), а на сайте их нет: про «??» вместо номеров или пустое поле титула студент узнаёт только из сводки ИИ (A3.3). Тексты находок — `message` из ответа сервера, руками их не писать.

**Коммиты:**
1. `feat(checks): checks panel with findings` — кнопка «Проверить отчёт» рядом со сборкой; находки списком, сначала ошибки, потом предупреждения. Клик по находке с `file` и `line` открывает строку в редакторе; `place` = `profile` или `fields` — профиль или «Данные работы» (F3.6); `build` — панель сборки. При `pdf_checked=false` — «PDF ещё собирается, проверки по нему будут позже» и повтор. В помощь (`help.md`) — как проверить отчёт.
2. `fix(pdf): save PDF under the server's file name` — «Скачать PDF» и «Экспорт PDF» сохраняют файл как `document.pdf` (`src/features/pdf/pdf-download.tsx:21`), хотя сервер отдаёт имя вида «ЛР3_Фамилия.pdf» (B3.2, [#102](https://github.com/Vovaprogrammer/BlaBlaTex/pull/102)).
3. `feat(projects): export with materials` — в экспорте выбор «вместе с материалами» (`export.zip?with_materials=1`, 9.1); в помощь — раздел «Как скачать свои данные».

**Готово, когда:** в живом приложении «Проверить отчёт» на проекте с пустым полем «Преподаватель» и ссылкой на несуществующий рисунок показывает `title-empty` и `ref-broken`, а клик ведёт к месту; PDF скачивается под именем с сервера; `pnpm lint && pnpm typecheck && pnpm test` зелёные.

---

## Этап 4 — русло 2

### F4.1 Токены и страница подключения MCP
**Статус:** сделана — [#90](https://github.com/Vovaprogrammer/BlaBlaTex/pull/90), [#169](https://github.com/Vovaprogrammer/BlaBlaTex/pull/169).

**Ветка:** `feat/f4.1-mcp-settings` · **Зависит от:** B4.1, A4.3

**Коммиты:**
1. `feat(settings): personal API tokens — create once, list, revoke`
2. `feat(settings): MCP setup page with copyable commands` — Claude Code (плагин), opencode, Cursor; тексты — из `docs/mcp.md` (A4.4).

### F4.2 SyncTeX
**Статус:** сделана — [#149](https://github.com/Vovaprogrammer/BlaBlaTex/pull/149)

**Ветка:** `feat/f4.2-synctex` · **Зависит от:** B4.3

**Коммиты:**
1. `feat(pdf): click in PDF opens source line` — Ctrl+клик.
2. `feat(editor): show cursor position in PDF`

### F4.3 Исправления по итоговой проверке
**Статус:** не начата — [#144](https://github.com/Vovaprogrammer/BlaBlaTex/issues/144)

Задачи из GitHub Issues с меткой `check` (T3.2, B4.5), а когда будет пилот вуза — и с меткой `pilot`. Каждая — отдельный PR.

---

## Этап 5 — ВКР

[Сценарии и границы первой версии](../requirements/vkr-product.md) · [Порядок и зависимости](vkr.md). Интерфейс можно разрабатывать с MSW после согласования формата данных.

### F5.1 Мастер ВКР
**Статус:** коммит 1 сделан — [#166](https://github.com/Vovaprogrammer/BlaBlaTex/pull/166). Коммит 2 ждёт B5.6 и B5.7.

**Ветка:** `feat/f5.1-vkr-wizard` · **Зависит от:** B5.1; сценарии импорта и кода подключаются с B5.6/B5.7 · **Контекст:** §9.1, §9.5, §10, §12.

**Коммиты:** `feat(vkr): create thesis from work and assignment data` — мастер с нуля, редактируемое задание, черновик, загрузка, замена и удаление подписанных сканов в данных работы; `feat(vkr): connect wizard import and supervisor code` — Word, подтверждение привязки и возврат к пропущенным шагам.

**Готово, когда:** можно создать ВКР без руководителя, заполнить задание позже или начать с Word, а ошибки формы сохраняют введённые данные. Для титула, задания, отзыва и рецензии видны загруженные сканы и доступны замена и удаление.

### F5.2 Рабочее окно ВКР
**Статус:** оглавление, навигация по PDF и материалы защиты сделаны — [#167](https://github.com/Vovaprogrammer/BlaBlaTex/pull/167). Чат по главе ждёт A5.1, ИИ-черновики защиты — A5.5, визуальный редактор — F5.3.

**Ветка:** `feat/f5.2-vkr-workspace` · **Зависит от:** B5.2, B5.3; чат по главе подключается с A5.1, ИИ-черновики защиты с A5.5 · **Контекст:** §6, §9.1, §9.3, §10, §12.

**Коммиты:** `feat(vkr): navigate chapters and document previews` — оглавление, главы, страницы, вкладки, чат в контексте главы и переключение результатов. Подключить визуальный редактор при готовности F5.3 и использовать переходы SyncTeX. `feat(vkr): create and download defense materials` — «Сделать презентацию», каркас по главам и ИИ-черновик, правка и скачивание доклада, скачивание презентации, раздатки и электронной копии.

**Готово, когда:** выбор главы открывает исходник и страницу PDF, курсор и PDF связаны, ИИ работает с активной главой. Студент может без модели создать каркас, собрать и скачать презентацию и раздатку. После интеграции с A5.5 он может запросить черновик, отредактировать и скачать доклад. Документы появляются после создания, лабораторные сохраняют свой интерфейс.

### F5.3 Визуальный редактор
**Статус:** сделана — [#168](https://github.com/Vovaprogrammer/BlaBlaTex/pull/168)

**Ветка:** `feat/f5.3-vkr-visual-editor` · **Зависит от:** — · **Контекст:** §7, §9.1, §10, §12.

**Коммиты:** `feat(editor): round-trip thesis latex` — визуальное представление и переключение в LaTeX с сохранением неизвестных блоков; `feat(editor): insert thesis structures and references` — панель, таблицы, формулы, списки, рисунки, ссылки и автоэкранирование.

**Готово, когда:** переключение и правка сохраняют исходник и неизвестные конструкции, поддерживаемые элементы вставляются без ручной вёрстки. Запасной вариант для пилота — LaTeX с панелью и автоэкранированием.

### F5.4 Предложения ИИ
**Статус:** сделана — [#179](https://github.com/Vovaprogrammer/BlaBlaTex/pull/179)

**Ветка:** `feat/f5.4-vkr-proposals` · **Зависит от:** B5.5 · **Контекст:** §8, §9.1, §9.3, §10, §12.

**Коммит:** `feat(vkr): review and apply individual proposal hunks` — отчёт, признаки предложения у главы, diff, отдельное принятие/отклонение и «устарел» с повторным запросом.

**Готово, когда:** студент может писать во время прогона и принять только нужный кусок. Интерфейс показывает конфликт и состояние черновой сборки.

### F5.5 Источники
**Статус:** сделана — [#178](https://github.com/Vovaprogrammer/BlaBlaTex/pull/178)

**Ветка:** `feat/f5.5-vkr-sources` · **Зависит от:** B5.4 · **Контекст:** §7, §9.1, §10, §12.

**Коммит:** `feat(vkr): manage and cite library sources` — поиск, ручные карточки, добавление из сайта и PDF, пометки и вставка ссылки со страницей.

**Готово, когда:** источник можно добавить каждым поддерживаемым способом и процитировать из редактора, происхождение видно без открытия карточки.

### F5.6 Импорт и вставка текста
**Статус:** не начата

**Ветка:** `feat/f5.6-vkr-import` · **Зависит от:** B5.6 · **Контекст:** §9.1, §9.3, §10, §12.

**Коммит:** `feat(vkr): preview imports and paste thesis text` — выбор цели импорта, отчёт, просмотр замены, вставка «как есть» и «с ИИ», подтверждение предложенных полей и записей.

**Готово, когда:** ошибку или пропущенный элемент можно исправить вручную, замена требует подтверждения, варианты с ИИ подключены после A5.1/A5.2.

### F5.7 Кабинет преподавателя
**Статус:** не начата

**Ветка:** `feat/f5.7-supervisor-workspace` · **Зависит от:** B5.7–B5.9, B5.11; сводка подключается с A5.3 · **Контекст:** §9.1, §9.3, §10, §12.

**Коммиты:** `feat(vkr): list linked work and open submitted versions` — список, код, уведомления, статусы, сообщение студента к открытой версии и три режима просмотра; `feat(vkr): review chapters and summarize submission changes` — сравнение, отметки глав, замечания и «Что изменилось?».

**Готово, когда:** руководитель находит новую версию, открывает главу или diff, ставит замечание и статус. Доступ соответствует связи и отправкам.

### F5.8 Отправки и замечания у студента
**Статус:** не начата

**Ветка:** `feat/f5.8-vkr-student-review` · **Зависит от:** B5.10; для приёмки сравнения нужен B5.9, индикаторов — B5.11, правок по замечанию — A5.1 с B5.10 · **Контекст:** §9.1, §9.3, §10, §12.

**Коммиты:** `feat(vkr): submit chapters for review and view versions` — отправка всей работы с главами на просмотр и сообщением руководителю, статус и сравнение; `feat(vkr): respond to supervisor feedback` — якоря, список замечаний, ответы, готовый текст, «исправлено» и предложение ИИ.

**Готово, когда:** студент проходит цикл повторной отправки и видит состояние замечаний, сохранённый PDF и черновик легко различить.

### F5.9 Проверки ВКР в интерфейсе
**Статус:** не начата

**Ветка:** `feat/f5.9-vkr-checks` · **Зависит от:** B5.12; проверка по смыслу подключается с A5.4 · **Контекст:** §9.1, §10, §12.

**Коммит:** `feat(vkr): show formatting and content checks` — отчёт, уровни, переход к месту и кнопка проверки по смыслу.

**Готово, когда:** участники видят отчёт проверенной версии, студент может открыть находку, интерфейс правильно различает предупреждения и причины блокировки отправки.

### F5.10 Сквозной сценарий ВКР
**Статус:** не начата

**Ветка:** `test/f5.10-vkr-e2e` · **Зависит от:** F5.1–F5.9 · **Контекст:** §10, §12; [docs/TESTING.md](../TESTING.md).

**Коммит:** `test(e2e): cover thesis review from docx to acceptance` — Playwright, синтетическая ВКР, два аккаунта и детерминированная модель.

**Готово, когда:** Word → ручная или подтверждённая правка → отправка с сообщением → замечание → исправление → повторная отправка → «Принято» проходит на compose. Тест проверяет запрет доступа к черновику и сохранность первой версии. Отдельный браузерный сценарий загружает, заменяет и удаляет подписанные сканы и скачивает собранную электронную копию.
