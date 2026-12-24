# Образ бэкенда. Один на два сервиса из ТЗ 7.2: `app` (HTTP) и `poster`
# (монтаж, публикация, мониторинг) — они различаются только переменной ROLE и
# командой запуска.
#
# Почему один образ, а не два. Кнопка «проверить аккаунт» в интерфейсе ходит
# браузером синхронно, то есть Chromium нужен и HTTP-процессу. Собирать два
# почти одинаковых образа ради экономии места — верный способ получить
# «у воркера работает, в API падает».

# Именно bookworm (Debian 12), а не trixie: `playwright install --with-deps`
# знает список системных библиотек только для поддерживаемых дистрибутивов, а
# на trixie откатывается к именам пакетов Ubuntu 20.04, части которых в Debian
# просто нет — сборка падает на шрифтах.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    # Браузеры ставим системно: их читает непривилегированный пользователь.
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    STORAGE_PATH=/data/storage \
    LOG_DIR=/var/log/app \
    # Модель распознавания речи качается при первом монтаже с субтитрами.
    # Держим её на томе, иначе пересоздание контейнера тянет ~500 МБ заново.
    HF_HOME=/data/models

# ffmpeg и ffprobe — для монтажа (Фаза 2); postgresql-client — чтобы можно
# было заглянуть в базу из контейнера, не поднимая отдельный.
#
# Зеркала переключаем на HTTPS: сети с закрытым исходящим 80-м портом
# встречаются чаще, чем хотелось бы, а apt по умолчанию ходит по HTTP —
# на такой сборка падает на середине списка пакетов.
RUN set -eux; \
    for src in /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources; do \
        if [ -f "$src" ]; then \
            sed -i 's|http://deb.debian.org|https://deb.debian.org|g' "$src"; \
        fi; \
    done; \
    apt-get update -o Acquire::Retries=5; \
    apt-get install -y --no-install-recommends -o Acquire::Retries=5 \
        ffmpeg \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-fra \
        tesseract-ocr-rus \
        fonts-dejavu-core \
        postgresql-client \
        curl \
        xvfb \
        x11vnc; \
    rm -rf /var/lib/apt/lists/*

# xvfb и x11vnc — для ручного входа. Когда автоматический вход невозможен
# (страница входа с датацентрового адреса отвечает 429, сессия отвергнута),
# человек входит сам: браузер поднимается здесь, на виртуальном экране, и
# показывается ему через VNC прямо в интерфейсе. Подробности — в
# `app/services/manual_login.py`.
#
# Порт VNC наружу не публикуется: до него дотягивается только сеть compose.

WORKDIR /app

# YouTube downloads use yt-dlp's bundled EJS with a supported JS runtime.
COPY --from=node:24-bookworm-slim /usr/local/bin/node /usr/local/bin/node

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Системные библиотеки Chromium ставит сам playwright — их список меняется от
# версии к версии, руками его повторять смысла нет.
#
# Кроме Chromium ставим настоящий Google Chrome, и публикация идёт именно
# через него. Причина не в удобстве: сборка Chromium от Playwright собрана без
# проприетарных кодеков, `canPlayType('video/mp4; codecs="avc1.42E01E"')`
# возвращает пустую строку. Instagram читает выбранный файл на стороне
# браузера и на H.264 отвечает «Браузер не смог считать этот видеофайл» —
# то есть ни один ролик через Chromium загрузить нельзя в принципе.
RUN python -m playwright install --with-deps chromium chrome \
    && rm -rf /var/lib/apt/lists/*

COPY . .

# Работаем не от root: контейнеру достаточно прав на хранилище и логи.
RUN useradd --create-home --uid 10001 autopost \
    && mkdir -p /data/storage /data/models /var/log/app \
    && chown -R autopost:autopost /data /var/log/app /app
USER autopost

EXPOSE 8000

# Роль по умолчанию — HTTP-сервис; poster переопределяет её в compose.
ENV ROLE=api

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
