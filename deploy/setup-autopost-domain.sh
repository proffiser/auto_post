#!/usr/bin/env bash
# Поднять домен AutoPost: nginx + сертификат Let's Encrypt.
#
# Запускать на сервере от root ПОСЛЕ того, как A-запись домена начнёт
# указывать на этот сервер. Скрипт идемпотентен: повторный запуск ничего не
# ломает и не выпускает сертификат заново, если он уже есть.
#
#   scp deploy/setup-autopost-domain.sh deploy/nginx/autopost.a-collection.ru.conf root@СЕРВЕР:/root/
#   ssh root@СЕРВЕР 'bash /root/setup-autopost-domain.sh'
#
# Переменные окружения:
#   DOMAIN — домен (по умолчанию autopost.a-collection.ru)
#   EMAIL  — почта для писем Let's Encrypt об истечении сертификата
#   CONF   — путь к файлу конфигурации nginx
#
# Имена переменных здесь латиницей не случайно: bash не разрешает не-ASCII в
# идентификаторах, и `ДОМЕН=...` он читает как имя команды, а не присваивание.

set -euo pipefail

DOMAIN="${DOMAIN:-autopost.a-collection.ru}"
EMAIL="${EMAIL:-}"
CONF_SRC="${CONF:-/root/autopost.a-collection.ru.conf}"
CONF_DST="/etc/nginx/sites-available/autopost"
CONF_LINK="/etc/nginx/sites-enabled/autopost"
UPSTREAM="127.0.0.1:8090"

step() { printf '\n=== %s\n' "$1"; }
fail() { printf 'ОШИБКА: %s\n' "$1" >&2; exit 1; }

step "1. Проверяю, что домен указывает сюда"
# Без этого certbot всё равно откажет, но уже после правки конфигурации —
# лучше остановиться раньше и с внятным текстом.
domain_ip="$(getent hosts "$DOMAIN" | head -1 | awk '{print $1}' || true)"
server_ip="$(curl -fsS --max-time 10 https://api.ipify.org || true)"
printf '  %s -> %s\n  этот сервер -> %s\n' "$DOMAIN" "${domain_ip:-не резолвится}" "${server_ip:-неизвестно}"
[ -n "$domain_ip" ] || fail "домен не резолвится — сначала заведите A-запись $DOMAIN -> $server_ip"
if [ -n "$server_ip" ] && [ "$domain_ip" != "$server_ip" ]; then
    fail "домен указывает на $domain_ip, а не на этот сервер ($server_ip)"
fi

step "2. Проверяю, что фронтенд слушает $UPSTREAM"
curl -fsS --max-time 5 "http://$UPSTREAM/" >/dev/null 2>&1 \
    || fail "по адресу $UPSTREAM никто не отвечает — поднимите контейнер autopost-frontend"
echo "  отвечает"

step "3. Ставлю конфигурацию nginx"
[ -f "$CONF_SRC" ] || fail "не найден файл конфигурации: $CONF_SRC"
# Домен в файле прописан явно; если запускают с другим — подставляем его.
sed "s/autopost\.a-collection\.ru/$DOMAIN/g" "$CONF_SRC" > "$CONF_DST"
ln -sfn "$CONF_DST" "$CONF_LINK"
nginx -t || fail "конфигурация nginx не проходит проверку"
systemctl reload nginx
echo "  установлена и перечитана"

step "4. Сертификат Let's Encrypt"
if [ -d "/etc/letsencrypt/live/$DOMAIN" ]; then
    echo "  сертификат уже есть, выпуск пропускаю"
else
    command -v certbot >/dev/null 2>&1 \
        || fail "certbot не установлен (apt install certbot python3-certbot-nginx)"
    if [ -n "$EMAIL" ]; then
        certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect
    else
        # Без почты Let's Encrypt не пришлёт напоминание об истечении, но
        # автопродление таймером certbot работает всё равно.
        certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos \
                --register-unsafely-without-email --redirect
    fi
fi

step "5. Проверяю, что всё поднялось"
code_root="$(curl -fsS -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/" || true)"
printf '  https://%s/ -> %s\n' "$DOMAIN" "${code_root:-нет ответа}"
code_api="$(curl -fsS -o /dev/null -w '%{http_code}' --max-time 15 "https://$DOMAIN/api/health" || true)"
printf '  https://%s/api/health -> %s\n' "$DOMAIN" "${code_api:-нет ответа}"

printf '\nГотово. Redirect URI для приложения TikTok:\n  https://%s/api/tiktok/callback\n' "$DOMAIN"
printf 'Его же пропишите в backend/.env как TIKTOK_REDIRECT_URI.\n'
