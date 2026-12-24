# syntax=docker/dockerfile:1

FROM node:22-bookworm-slim AS frontend-builder

ARG NPM_CONFIG_REGISTRY=https://registry.npmmirror.com

ENV NPM_CONFIG_REGISTRY=${NPM_CONFIG_REGISTRY} \
    COREPACK_NPM_REGISTRY=${NPM_CONFIG_REGISTRY}

WORKDIR /build
RUN corepack enable

COPY pnpm-lock.yaml pnpm-workspace.yaml ./
COPY frontend/package.json frontend/package.json
# --mount=type=cache:pnpm store / corepack 下载缓存常驻 BuildKit 状态(CI 侧为
# docker-container builder 的持久卷),lockfile 变更导致本层重跑时只下载变更依赖,
# 不再整树冷装(数百 MB 依赖完整冷装需数分钟)
RUN --mount=type=cache,target=/root/.cache/node/corepack \
    --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile --filter zly-ai-video-studio-webui...

COPY frontend frontend
# build:docker = tsc -b + clean-dist + vite build;vitest 全量测试(170+ 文件)不进
# 镜像构建——本层在 COPY frontend 之后,任何前端改动都会重跑,把测试放这里等于
# 每次发版都全量回归,是过去 30 分钟级构建的最大头;测试由 CI 独立 job
# (deploy.yml 的 frontend-test)与镜像构建并行执行,失败则本次不部署
RUN pnpm --filter zly-ai-video-studio-webui build:docker


FROM node:24-bookworm-slim AS workspace-dsh
WORKDIR /runtime
COPY backend/workspace_dsh/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --omit=dev --ignore-scripts --no-audit --no-fund
COPY backend/workspace_dsh/*.mjs ./
RUN node --check worker.mjs && node --check native.mjs

FROM python:3.11-slim-bookworm AS runtime

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    ZLY_AI_VIDEO_STUDIO_WORKBENCH_PORT=18189 \
    ZLY_AI_VIDEO_STUDIO_DATA_DIR=/var/lib/zly-ai-video-studio

WORKDIR /app

COPY backend/requirements.txt /tmp/requirements.txt
# --mount=type=cache:pip wheel 缓存常驻,requirements 变更时只下载新增包;
# 因此 requirements 安装去掉 --no-cache-dir(它会禁用缓存目录,让挂载失效)
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --prefer-binary -r /tmp/requirements.txt \
    && addgroup --system zlyai \
    && adduser --system --ingroup zlyai --home /app zlyai \
    && mkdir -p /var/lib/zly-ai-video-studio /app/results \
    && chown -R zlyai:zlyai /var/lib/zly-ai-video-studio /app/results

COPY backend backend
COPY --from=workspace-dsh /usr/local/bin/node /usr/local/bin/node
COPY --from=workspace-dsh /runtime/node_modules backend/workspace_dsh/node_modules
RUN printf '%s\n' '{"kind":"start","prompt":"health","schemas":[]}' '{"kind":"reply","text":"ready","calls":[],"tools":[]}' \
    | node backend/workspace_dsh/worker.mjs | grep -q '"kind":"done"'
COPY local_video_studio.py local_video_studio.py
COPY docs docs
COPY sql sql
COPY --from=frontend-builder /build/frontend/dist frontend/dist

USER zlyai
EXPOSE 18189
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c 'import os, urllib.request; urllib.request.urlopen("http://127.0.0.1:" + os.environ["ZLY_AI_VIDEO_STUDIO_WORKBENCH_PORT"] + "/api/health", timeout=3)'

CMD ["sh", "-c", "python -m uvicorn backend.app.main:app --host 0.0.0.0 --port $ZLY_AI_VIDEO_STUDIO_WORKBENCH_PORT"]
