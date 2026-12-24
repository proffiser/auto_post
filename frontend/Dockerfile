# Сборка фронтенда и раздача статики nginx (ТЗ 7.2, сервис frontend).

FROM node:22-alpine AS build

WORKDIR /app

# Слой с зависимостями отдельно: пока package-lock не менялся, npm ci не
# повторяется при каждой правке кода.
COPY package.json package-lock.json ./
RUN npm ci

COPY . .

# В контейнере мок-слой не нужен: рядом настоящий бэкенд, запросы уходят на
# /api, а его проксирует nginx.
ENV VITE_USE_MOCK=0 \
    VITE_API_BASE=/api
ARG VITE_STAGE_BANNER=0
ARG VITE_VMOS_ENABLED=0
ARG VITE_VMOS_ONLY_PUBLISHING=0
ARG VITE_MAX_UPLOAD_MB=500
RUN npm run build

FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
ARG NGINX_CLIENT_MAX_BODY_SIZE=512m
RUN sed -i "s/client_max_body_size 512m;/client_max_body_size ${NGINX_CLIENT_MAX_BODY_SIZE};/" /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

# Именно 127.0.0.1, а не localhost: внутри контейнера имя резолвится сначала
# в ::1, а nginx слушает только IPv4 — проверка стучалась бы не туда.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD wget --quiet --spider http://127.0.0.1/ || exit 1
