# Образ сервиса компиляции LaTeX (architecture.md, раздел 6).
# Год TeX Live — в теге. Отпечаток закрепляет конкретную сборку: без него тег могут
# пересобрать, и результат сборок поменяется незаметно.
# Меняете образ так, что может поменяться PDF, — поднимите COMPILER_VERSION ниже.
FROM texlive/texlive:TL2025-historic@sha256:7056390eac37715fd3e01875037ceb4016cb17d44c611f7bbbfa7a012007979f

# Liberation Serif, Sans и Mono совпадают по метрикам с Times New Roman, Arial и Courier New
# и содержат кириллицу. Кэш fontconfig строится здесь: во время работы корень только для чтения.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-liberation2 \
    && rm -rf /var/lib/apt/lists/* \
    && fc-cache -f

# Biber из TeX Live распаковывает исполняемые файлы в /tmp, где в сервисе действует noexec.
# Устанавливаем Perl-версию 2.21, совместимую с biblatex 3.21 из TeX Live 2025.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libautovivification-perl libbusiness-isbn-perl libbusiness-ismn-perl libbusiness-issn-perl \
       libclass-accessor-perl libconfig-autoconf-perl libdata-compare-perl libdata-dump-perl \
       libdata-uniqid-perl libdatetime-calendar-julian-perl libdatetime-format-builder-perl \
       libencode-eucjpascii-perl libencode-hanextra-perl libencode-jis2k-perl \
       libextutils-libbuilder-perl libfile-slurper-perl libio-string-perl libipc-run3-perl \
       liblingua-translit-perl liblist-allutils-perl liblist-moreutils-perl liblog-log4perl-perl \
       liblwp-protocol-https-perl libmodule-build-perl libmozilla-ca-perl libparse-recdescent-perl \
       libperlio-utf8-strict-perl libregexp-common-perl libsort-key-perl libtext-bibtex-perl \
       libtext-csv-perl libtext-csv-xs-perl libtext-roman-perl libunicode-linebreak-perl \
       libxml-libxml-simple-perl libxml-libxslt-perl libxml-writer-perl \
    && texlive_biber="$(command -v biber)" \
    && curl -fsSL https://codeload.github.com/plk/biber/tar.gz/e643b3c -o /tmp/biber.tar.gz \
    && echo '2d9e006b6a720bd016c4c6cff9794ca6f1291006c9a49ff5eacd865fb9855c41  /tmp/biber.tar.gz' | sha256sum -c - \
    && tar -xzf /tmp/biber.tar.gz -C /tmp \
    && cd /tmp/biber-e643b3c \
    && perl Build.PL \
    && ./Build \
    && ./Build install \
    && ln -sf /usr/local/bin/biber "$texlive_biber" \
    && biber --version \
    && rm -rf /tmp/biber.tar.gz /tmp/biber-e643b3c /var/lib/apt/lists/*

# В базовом образе не собран xelatex.fmt (форматы pdflatex и lualatex есть).
# Без него XeLaTeX пытается собрать формат при каждом запуске и не может: корень только для чтения.
RUN fmtutil-sys --byengine xetex > /dev/null
RUN latexdiff --version

# Сборки идут не от root. Домашняя папка нужна под кэши fontconfig и TeX.
# uid 10001 повторён в tmpfs для /home/compiler в docker-compose.yml — меняются вместе.
RUN useradd --system --uid 10001 --create-home --home-dir /home/compiler \
        --shell /usr/sbin/nologin compiler

# Python 3.12 для HTTP-сервиса ставит uv: в базовом образе Python другой версии.
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_PROJECT_ENVIRONMENT=/opt/blablatex/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /opt/blablatex/compiler
# Сначала только зависимости: этот слой пересобирается, лишь когда меняется uv.lock.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache --no-install-project
# Сам сервис ставится пакетом: так появляется команда check-template, а app
# импортируется из любой рабочей папки.
COPY app ./app
RUN uv sync --locked --no-dev --no-cache --no-editable

# Общий класс шаблонов — из второго контекста сборки с именем templates, папки templates/
# в корне репозитория: `docker build --build-context templates=templates compiler` (compose
# передаёт его сам, additional_contexts). В dev compose монтирует папку поверх, и класс
# меняется без пересборки образа.
COPY --from=templates _shared /opt/blablatex/tex

# Общий класс шаблонов (templates/_shared) лежит в /opt/blablatex/tex.
# «//» — искать и во вложенных папках, пустой элемент в конце — стандартные пути TeX Live.
# openin_any/openout_any=p: TeX не читает и не пишет по абсолютным путям и через «..»,
# только в рабочей папке и в своих системных деревьях. shell_escape=f — \write18 выключен
# даже в ограниченном режиме, вдобавок к -no-shell-escape.
ENV TEXINPUTS=.:/opt/blablatex/tex//: \
    openin_any=p \
    openout_any=p \
    shell_escape=f \
    HOME=/home/compiler \
    PATH=/opt/blablatex/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Версия сборочного окружения: бэкенд берёт её из GET /health и кладёт в ключ кэша сборок
# (architecture.md 6). Поднимайте при любом изменении, от которого может поменяться PDF:
# базовый образ, шрифты, команда latexmk в app/runner.py. Иначе бэкенд выдаст из кэша PDF,
# собранный старым окружением. Задана в самом конце — смена не пересобирает слои выше.
ENV COMPILER_VERSION=2025.3

USER compiler
# Отсюда check-template видит шаблоны по путям templates/<slug>: compose монтирует их в /srv/templates.
WORKDIR /srv
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
