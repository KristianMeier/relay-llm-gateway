# The learning site. Two stages: Node builds the files, nginx serves them.
# Node and node_modules are not in the finished image.
# Build context is the repo root, because the page shows excerpts of the real
# source files and the measured numbers in docs/load-test.json.
FROM node:22-alpine AS build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY relay /app/relay
COPY docker-compose.yml /app/
COPY docs/load-test.json /app/docs/
COPY frontend ./
RUN npm test && npm run build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/frontend/dist /usr/share/nginx/html
ENV RELAY_PORT=8000 GRAFANA_PORT=3000 JAEGER_PORT=16686
HEALTHCHECK --interval=5s --timeout=3s --retries=10 CMD wget -qO /dev/null http://127.0.0.1:8080/ || exit 1
