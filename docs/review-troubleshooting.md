# Если Codex CLI не может прочитать изменения

В [#151](https://github.com/Vovaprogrammer/BlaBlaTex/pull/151), [#152](https://github.com/Vovaprogrammer/BlaBlaTex/pull/152), [#153](https://github.com/Vovaprogrammer/BlaBlaTex/pull/153) и [#173](https://github.com/Vovaprogrammer/BlaBlaTex/pull/173) описаны сбои чтения локальных изменений или запуска Git и терминала внутри ревью. Доступность `codex review --help` подтверждает наличие команды. Чтобы считать запуск успешным, нужен отчёт по изменениям целевой ветки.

## Проверь рабочее дерево и базу

Проверь путь и базу из worktree задачи.

```powershell
git rev-parse --show-toplevel
git branch --show-current
git status --short
git fetch origin develop
git merge-base origin/develop HEAD
git log --oneline origin/develop..HEAD
git diff --stat origin/develop...HEAD
```

Сверь путь и ветку с задачей. Если Git сообщает об ошибке, устрани её и повтори проверку. Пустой diff допустим, если изменения уже вошли в базу. Для старого PR в таком случае используй вкладку **Files changed**, чтобы проверить именно изменения этого PR.

Если `codex review` падает на инициализации с `unable to open database file` или `Access is denied`, проверь доступ CLI к его каталогу состояния. Если ошибка `app runtime provisioning service is unavailable` возникает при запуске вложенной команды, а Git выше работает, проблема в запуске команды внутри ревью. В обоих случаях можно продолжить проверку из текущей сессии.

## Проверь изменения из текущей сессии

Если Git читает диапазон, а CLI сообщает, что не может его открыть, используй доступное в Codex ревью ветки с той же базой. Если и оно не запускается, выполни самопроверку в текущей сессии:

```powershell
git diff --check origin/develop...HEAD
git diff origin/develop...HEAD
```

Разбери diff, прочитай затронутые вызовы и тесты, проверь изменения поведения и исправь подтверждённые находки. `git diff --check` проверяет пробелы и маркеры конфликтов. Проверку поведения выполняет ревью.

Укажи в описании PR диапазон, сбой инструмента, что просмотрено вручную и какие находки исправлены. Если нужен отдельный просмотр уже опубликованного PR, используй ревью с настроенным доступом к репозиторию на GitHub. Такой запуск помог проверить изменения в [#155](https://github.com/Vovaprogrammer/BlaBlaTex/pull/155). Если среда блокирует передачу diff отдельному инструменту, выполни проверку в текущей сессии.
