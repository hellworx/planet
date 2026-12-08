# demo - Angular map app for the planet stack
# stage 1 builds the app, stage 2 nginx serves the static build; the stack's
# nginx router serves it at / and routes /tiles/osm/, /tiles/gl/ and
# /nominatim/ to their services (same-origin for the browser, no CORS)

FROM node:22-alpine AS build
WORKDIR /app
# .npmrc carries the legacy-peer-deps workaround for the npm 10.9 arborist bug
COPY package.json package-lock.json .npmrc ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist/demo/browser /usr/share/nginx/html
EXPOSE 80
