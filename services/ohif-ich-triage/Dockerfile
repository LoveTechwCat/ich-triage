# OHIF Viewer 3.13.13 built from source with the ICH Triage extension and mode. The stock ohif/app image cannot
# load a React panel at runtime, so the extension is compiled in. Final stage as in OHIF's own Dockerfile.
FROM node:24.15.0-slim AS builder
RUN apt-get update && apt-get install -y --no-install-recommends build-essential python3 git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN npm install -g pnpm@12.8.1
ARG OHIF_VERSION=v3.13.13
RUN git clone --depth 1 --branch ${OHIF_VERSION} https://github.com/OHIF/Viewers.git /usr/src/app
WORKDIR /usr/src/app
ENV PATH=/usr/src/app/node_modules/.bin:$PATH
COPY extension/package.json extensions/ich-triage/package.json
COPY mode/package.json modes/ich-triage/package.json
# The extension is loaded by default so its study list column and alerts work outside the mode too.
RUN node -e " \
  const fs = require('fs'); const path = 'platform/app/pluginConfig.json'; \
  const config = JSON.parse(fs.readFileSync(path)); \
  config.extensions.push({ packageName: '@medical-ai/ohif-extension-ich-triage', default: true, version: '0.1.0' }); \
  config.modes.push({ packageName: '@medical-ai/ohif-mode-ich-triage' }); \
  fs.writeFileSync(path, JSON.stringify(config, null, 2));"
RUN pnpm install --no-frozen-lockfile
COPY extension extensions/ich-triage
COPY mode modes/ich-triage
ENV QUICK_BUILD=true APP_CONFIG=config/default.js PUBLIC_URL=/
RUN pnpm run build && sh .docker/compressDist.sh

FROM nginxinc/nginx-unprivileged:1.27-alpine
ENV PUBLIC_URL=/ PORT=8080
USER root
RUN rm /etc/nginx/conf.d/default.conf
COPY --from=builder --chown=nginx:nginx /usr/src/app/.docker/Viewer-v3.x /usr/src
COPY --from=builder --chown=nginx:nginx /usr/src/app/platform/app/dist /usr/share/nginx/html
RUN chmod 777 /usr/src/entrypoint.sh && chmod -R 777 /usr/share/nginx/html
USER nginx
ENTRYPOINT ["/usr/src/entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
