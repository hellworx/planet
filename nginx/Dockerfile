# nginx - the planet stack's router: routing + on-disk tile caching.
# Full nginx.conf replaces the image default (the shared proxy_cache_path
# zones live in the http context, so a conf.d snippet is not enough).
# The image tag is pinned through the compose build arg (NGINX_VERSION).

ARG NGINX_VERSION=1.29-alpine
FROM nginx:${NGINX_VERSION}

COPY nginx.conf /etc/nginx/nginx.conf

# the per-style cache paths live below these roots; nginx only creates the
# leaf, so seed them before validating the config at build time
RUN mkdir -p /var/cache/nginx/osm /var/cache/nginx/styles \
        /var/cache/nginx/shared && nginx -t
