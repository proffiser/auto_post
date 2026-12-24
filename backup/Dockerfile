# Сервис бэкапов (ТЗ 7.5): ежедневный pg_dump, хранение 14 последних.
#
# Базовый образ — тот же postgres, что и у базы: pg_dump обязан быть той же
# мажорной версии, иначе он откажется дампить более новый сервер.

FROM postgres:16-alpine

COPY backup.sh /usr/local/bin/backup.sh
RUN chmod +x /usr/local/bin/backup.sh

# Пароль берётся из PGPASSWORD, каталог дампов — том из compose.
ENV BACKUP_DIR=/backups \
    BACKUP_KEEP=14 \
    BACKUP_INTERVAL_SEC=86400

VOLUME ["/backups"]

ENTRYPOINT ["/usr/local/bin/backup.sh"]
