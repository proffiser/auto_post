#!/bin/sh
# Ежедневный дамп базы с хранением последних BACKUP_KEEP штук (ТЗ 7.5).
#
# Вместо cron — обычный цикл: переменные окружения тут видны как есть, вывод
# идёт в лог контейнера, а расписание задаётся одной переменной. cron в
# контейнере пришлось бы отдельно кормить окружением и отдельно читать его логи.

set -eu

: "${POSTGRES_HOST:=postgres}"
: "${POSTGRES_PORT:=5432}"
: "${POSTGRES_USER:=autoposter}"
: "${POSTGRES_DB:=autoposter}"
: "${BACKUP_DIR:=/backups}"
: "${BACKUP_KEEP:=14}"
: "${BACKUP_INTERVAL_SEC:=86400}"

mkdir -p "$BACKUP_DIR"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') | backup | $1"
}

make_dump() {
    stamp=$(date '+%Y-%m-%d_%H%M')
    target="$BACKUP_DIR/autoposter_$stamp.sql.gz"
    tmp="$target.part"

    # Пишем во временный файл: если pg_dump оборвётся, в папке не останется
    # обрезанного дампа, который выглядит как настоящий.
    if pg_dump --host "$POSTGRES_HOST" --port "$POSTGRES_PORT" \
               --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
               --no-owner --no-privileges | gzip > "$tmp"; then
        mv "$tmp" "$target"
        log "готов дамп $(basename "$target") ($(du -h "$target" | cut -f1))"
    else
        rm -f "$tmp"
        log "ОШИБКА: pg_dump не отработал"
        return 1
    fi
}

rotate() {
    total=$(ls -1 "$BACKUP_DIR"/autoposter_*.sql.gz 2>/dev/null | wc -l)
    if [ "$total" -gt "$BACKUP_KEEP" ]; then
        extra=$((total - BACKUP_KEEP))
        ls -1t "$BACKUP_DIR"/autoposter_*.sql.gz | tail -n "$extra" | while read -r old; do
            rm -f "$old"
            log "удалён старый дамп $(basename "$old")"
        done
    fi
}

log "запущен: каждые ${BACKUP_INTERVAL_SEC}с, хранение $BACKUP_KEEP дампов"

while true; do
    if make_dump; then
        rotate
    fi
    sleep "$BACKUP_INTERVAL_SEC"
done
