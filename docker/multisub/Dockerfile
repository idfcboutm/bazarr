# Build with the Node version from frontend/.nvmrc, without adding Node to the runtime.
FROM node:24.18.0-bookworm-slim@sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json frontend/.nvmrc ./
RUN test "$(node -p 'process.versions.node')" = "$(tr -d '\r\n' < .nvmrc)" \
    && HUSKY=0 npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run check:ts && npm run build \
    && test -s build/index.html && grep -rqF 'Forced versions' build/assets

# Keep LinuxServer's /init, --no-update, abc user, Python environment and /config.
FROM lscr.io/linuxserver/bazarr:v1.6.3-ls377@sha256:eadd15749fabef3d6a8e4c65488bf71ee4df82e16c8bc7a030abedb0078d3fdb
ARG REVISION=local
LABEL org.opencontainers.image.source="https://github.com/idfcboutm/bazarr" \
      org.opencontainers.image.title="Bazarr MultiSub" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.version="1.6.3+multisub" \
      org.opencontainers.image.licenses="GPL-3.0"
RUN test "$(cat /app/bazarr/bin/VERSION)" = "v1.6.3" \
    && test -f /app/bazarr/bin/frontend/build/index.html \
    && rm -rf /app/bazarr/bin/frontend/build \
    && rm -f /app/bazarr/bin/custom_libs/subliminal_patch/providers/yavkanet.py \
    && printf 'UpdateMethod=External\nUpdateMethodMessage=Update the MultiSub container image.\nPackageVersion=1.6.3+multisub.%s\nPackageAuthor=idfcboutm\n' \
        "$REVISION" > /app/bazarr/package_info
COPY bazarr/ /app/bazarr/bin/bazarr/
COPY custom_libs/ /app/bazarr/bin/custom_libs/
COPY migrations/ /app/bazarr/bin/migrations/
COPY --from=ui /src/frontend/build/ /app/bazarr/bin/frontend/build/
COPY LICENSE /app/bazarr/bin/LICENSE
