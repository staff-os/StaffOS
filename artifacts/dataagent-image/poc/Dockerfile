# DataAgent 自建镜像 PoC —— 验证脱离 registry.example.com 能否完整构建。
#
# 与现网做法的区别：
#   现网  artifacts/dataagent-image/Dockerfile  =  FROM 上游成品镜像 + 叠 bridge（薄派生）
#   本文件                                      =  从 python:slim 起，自己走完 base + app + bridge
#
# 两个构建上下文：
#   默认上下文  = staffos 仓库根（取 bridges/dataagent、artifacts/dataagent-image）
#   dataagent   = DataAgent 源码目录（--build-context dataagent=<path>），即 agent/dataagent
#
# 上游对应关系：stage runtime-base 对应 Dockerfile.base，其余 stage 对应 Dockerfile。
# 瘦身点集中在 runtime stage：只捡运行期真正要的，vendor 归档与 devDependencies 一律不进最终层。

ARG PYTHON_BASE=docker.m.daocloud.io/library/python:3.12.11-slim-trixie

# =============================================================================
# stage 1: runtime-base —— 对应上游 Dockerfile.base
# =============================================================================
FROM ${PYTHON_BASE} AS runtime-base

ARG TARGETARCH
ARG DEBIAN_FRONTEND=noninteractive
ARG DATA_AGENT_UID=10001
ARG DATA_AGENT_GID=10001
ARG BASE_VERSION=poc
# 上游锁死 http://mirrors.tuna...；某些网络只放行 443，这里做成可换。
ARG APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
# 运行期若不需要现场编译 Python 扩展，可传 0 省掉整套工具链（约 400 MB）。
ARG WITH_BUILD_ESSENTIAL=1

ENV NODE_ENV=production \
  DATA_AGENT_TOOLS_DIR=/opt/dataagent/tools \
  DATA_AGENT_BUN_PATH=/opt/dataagent/tools/bun/bin/bun \
  DATA_AGENT_NODE_PATH=/opt/dataagent/tools/node/bin/node \
  DATA_AGENT_PYTHON_PATH=/opt/dataagent/python-runtime/bin/python3 \
  DATA_AGENT_OFFICECLI_PATH=/opt/dataagent/tools/officecli/bin/officecli \
  DATA_AGENT_LITEPARSE_PATH=/opt/dataagent/python-runtime/bin/lit \
  DATA_AGENT_RIPGREP_PATH=/opt/dataagent/tools/ripgrep/bin/rg \
  BUN_INSTALL=/opt/dataagent/tools/bun \
  PYTHON=/opt/dataagent/python-runtime/bin/python3 \
  PIP_CONFIG_FILE=/opt/dataagent/python-runtime/pip.conf \
  PYTHONDONTWRITEBYTECODE=1 \
  DATA_AGENT_BASE_VERSION=${BASE_VERSION} \
  PATH=/opt/dataagent/tools/bun/bin:/opt/dataagent/tools/node/bin:/opt/dataagent/python-runtime/bin:/opt/dataagent/tools/officecli/bin:/opt/dataagent/tools/ripgrep/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

WORKDIR /app
USER root

RUN set -eux; \
  rm -f /etc/apt/apt.conf.d/docker-clean; \
  for f in /etc/apt/sources.list.d/debian.sources /etc/apt/sources.list; do \
    [ -f "$f" ] || continue; \
    sed -i \
      -e "s|http://deb.debian.org/debian-security|${APT_MIRROR}/debian-security|g" \
      -e "s|http://security.debian.org/debian-security|${APT_MIRROR}/debian-security|g" \
      -e "s|http://deb.debian.org/debian|${APT_MIRROR}/debian|g" \
      "$f"; \
  done; \
  apt-get update -o APT::Update::Error-Mode=any -o Acquire::Retries=5 -o Acquire::http::Timeout=30; \
  packages="bash ca-certificates curl fontconfig libicu76 gosu"; \
  if [ "${WITH_BUILD_ESSENTIAL}" = "1" ]; then packages="${packages} build-essential"; fi; \
  for package in ${packages}; do \
    apt-get install -y --no-install-recommends -o Acquire::Retries=5 -o Dpkg::Use-Pty=0 "$package"; \
    apt-get clean; \
  done; \
  rm -rf /var/lib/apt/lists/*

# 关键瘦身点：上游用 6 条 COPY 把 desktop/vendor（637 MB，含 darwin/windows/arm64）
# 塞进 /tmp，最后一条 RUN 再 rm。删除发生在后续层，那 6 个 COPY 层永久留在镜像里。
# 改成 bind mount：归档只在构建期可见，不产生任何层。
RUN --mount=type=bind,from=dataagent,source=desktop/vendor,target=/tmp/vendor,ro \
  set -eux; \
  build_python="$(command -v python3)"; \
  case "${TARGETARCH}" in \
    amd64) vt="linux-x64"; liteparse_wheel="liteparse-2.1.1-cp312-cp312-manylinux_2_28_x86_64.whl" ;; \
    arm64) vt="linux-arm64"; liteparse_wheel="liteparse-2.1.1-cp312-cp312-manylinux_2_28_aarch64.whl" ;; \
    *) echo "Unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
  esac; \
  export VT="${vt}"; \
  mkdir -p /opt/dataagent/tools/bun/bin /opt/dataagent/tools/node /opt/dataagent/tools/officecli/bin \
           /opt/dataagent/tools/ripgrep/bin /opt/dataagent/python-runtime \
           /tmp/x/node /tmp/x/rg /tmp/x/py; \
  bun_archive=$("${build_python}" -c 'import json,os;print(json.load(open("/tmp/vendor/bun-runtime/manifest.json",encoding="utf-8"))["platforms"][os.environ["VT"]]["archive"])'); \
  "${build_python}" -m zipfile -e "/tmp/vendor/bun-runtime/${bun_archive}" /opt/dataagent/tools/bun/bin; \
  bun_root="$(find /opt/dataagent/tools/bun/bin -mindepth 1 -maxdepth 1 -type d | head -n 1)"; \
  test -n "$bun_root"; mv "$bun_root/bun" /opt/dataagent/tools/bun/bin/bun; rm -rf "$bun_root"; \
  chmod +x /opt/dataagent/tools/bun/bin/bun; \
  python_archive=$("${build_python}" -c 'import json,os;print(json.load(open("/tmp/vendor/python-runtime/manifest.json",encoding="utf-8"))["platforms"][os.environ["VT"]]["archive"])'); \
  "${build_python}" -c 'import sys,tarfile;tarfile.open(sys.argv[1],"r:*").extractall(sys.argv[2])' "/tmp/vendor/python-runtime/${python_archive}" /tmp/x/py; \
  python_root="$(dirname "$(dirname "$(find /tmp/x/py -path '*/bin/python3' | head -n 1)")")"; \
  test -n "$python_root"; cp -a "$python_root"/. /opt/dataagent/python-runtime/; \
  ln -sf /opt/dataagent/python-runtime/bin/python3 /opt/dataagent/python-runtime/bin/python; \
  printf '%s\n' '[global]' 'index-url = https://pypi.tuna.tsinghua.edu.cn/simple' 'trusted-host = pypi.tuna.tsinghua.edu.cn' 'timeout = 120' >/opt/dataagent/python-runtime/pip.conf; \
  node_archive=$("${build_python}" -c 'import json,os;print(json.load(open("/tmp/vendor/node-runtime/manifest.json",encoding="utf-8"))["platforms"][os.environ["VT"]]["archive"])'); \
  "${build_python}" -c 'import sys,tarfile;tarfile.open(sys.argv[1],"r:*").extractall(sys.argv[2])' "/tmp/vendor/node-runtime/${node_archive}" /tmp/x/node; \
  node_root="$(find /tmp/x/node -mindepth 1 -maxdepth 1 -type d | head -n 1)"; \
  test -n "$node_root"; cp -a "$node_root"/. /opt/dataagent/tools/node/; \
  cp -a /tmp/vendor/node-runtime/manifest.json /tmp/vendor/node-runtime/LICENSE.txt /opt/dataagent/tools/node/; \
  cp -a "/tmp/vendor/officecli/${vt}/officecli" /opt/dataagent/tools/officecli/bin/officecli; \
  chmod +x /opt/dataagent/tools/officecli/bin/officecli; \
  ripgrep_archive=$("${build_python}" -c 'import json,os;print(json.load(open("/tmp/vendor/ripgrep/manifest.json",encoding="utf-8"))["assets"][os.environ["VT"]]["archive"])'); \
  "${build_python}" -c 'import sys,tarfile;tarfile.open(sys.argv[1],"r:*").extractall(sys.argv[2])' "/tmp/vendor/ripgrep/${ripgrep_archive}" /tmp/x/rg; \
  rg_path="$(find /tmp/x/rg -name rg -type f | head -n 1)"; test -n "$rg_path"; \
  cp -a "$rg_path" /opt/dataagent/tools/ripgrep/bin/rg; chmod +x /opt/dataagent/tools/ripgrep/bin/rg; \
  cp -a /tmp/vendor/ripgrep/manifest.json /tmp/vendor/ripgrep/LICENSE.txt /opt/dataagent/tools/ripgrep/; \
  /opt/dataagent/python-runtime/bin/python3 -m pip install --no-index --no-deps --force-reinstall \
    --no-warn-script-location "/tmp/vendor/liteparse/wheels/${liteparse_wheel}"; \
  printf '%s\n' 'export PIP_CONFIG_FILE="${PIP_CONFIG_FILE:-/opt/dataagent/python-runtime/pip.conf}"' \
    'export PATH="/opt/dataagent/tools/bun/bin:/opt/dataagent/tools/node/bin:/opt/dataagent/python-runtime/bin:/opt/dataagent/tools/officecli/bin:/opt/dataagent/tools/ripgrep/bin:${PATH}"' \
    >/etc/profile.d/dataagent-runtime-path.sh; \
  chmod 644 /etc/profile.d/dataagent-runtime-path.sh; \
  (getent group dataagent >/dev/null || groupadd --gid "${DATA_AGENT_GID}" dataagent); \
  (id -u dataagent >/dev/null 2>&1 || useradd --uid "${DATA_AGENT_UID}" --gid "${DATA_AGENT_GID}" \
     --home-dir /home/dataagent --create-home --shell /bin/bash dataagent); \
  mkdir -p /data; chown -R dataagent:dataagent /home/dataagent /data; \
  command -v gosu; \
  /opt/dataagent/tools/bun/bin/bun --version; \
  /opt/dataagent/tools/node/bin/node --version; \
  /opt/dataagent/tools/node/bin/npm --version; \
  /opt/dataagent/tools/node/bin/npx --version; \
  /opt/dataagent/python-runtime/bin/python3 --version; \
  /opt/dataagent/tools/ripgrep/bin/rg --version; \
  /opt/dataagent/python-runtime/bin/lit --version; \
  /opt/dataagent/tools/officecli/bin/officecli --version || echo "[poc] officecli 自检失败，保留二进制"; \
  find /opt/dataagent/python-runtime -name direct_url.json -type f -delete; \
  find /opt/dataagent/python-runtime -name '*.pyc' -type f -delete; \
  find /opt/dataagent/python-runtime -name __pycache__ -type d -prune -exec rm -rf {} +; \
  rm -rf /tmp/x

# =============================================================================
# stage 2: deps-prod —— 只装生产依赖（上游三处 bun install 都没有 --production）
# =============================================================================
FROM runtime-base AS deps-prod

ENV npm_config_registry=https://registry.npmmirror.com \
    BUN_CONFIG_REGISTRY=https://registry.npmmirror.com
WORKDIR /app

COPY --from=dataagent package.json bun.lock ./
RUN bash -lc 'for a in 1 2 3; do bun install --production --frozen-lockfile && exit 0; rm -rf /root/.bun/install/cache; echo "[deps-prod root] retry $a" >&2; done; exit 1'

COPY --from=dataagent adapters/package.json adapters/bun.lock ./adapters/
RUN cd adapters && bash -lc 'for a in 1 2 3; do bun install --production --frozen-lockfile && exit 0; rm -rf /root/.bun/install/cache; echo "[deps-prod adapters] retry $a" >&2; done; exit 1'

# =============================================================================
# stage 3: h5-builder —— 构建 H5 dist 与 bootstrap-data，devDependencies 只活在这一层
# =============================================================================
FROM runtime-base AS h5-builder

ENV npm_config_registry=https://registry.npmmirror.com \
    BUN_CONFIG_REGISTRY=https://registry.npmmirror.com \
    ELECTRON_SKIP_BINARY_DOWNLOAD=1
WORKDIR /app

# 根依赖对 desktop 构建是必需的：desktop/src/features/assistant/themePackages.ts
# import 了 '@zip.js/zip.js'，而这个包只在根 package.json 里。desktop 没有自己的副本，
# 靠 node 从 /app/desktop 向上查到 /app/node_modules 才解析得到。少这一步 tsc 直接
# TS2307。这里装全量（含 devDependencies），反正这一层不进最终镜像。
COPY --from=dataagent package.json bun.lock ./
RUN bash -lc 'for a in 1 2 3; do bun install --frozen-lockfile && exit 0; rm -rf /root/.bun/install/cache; echo "[h5 root] retry $a" >&2; done; exit 1'

COPY --from=dataagent desktop/package.json desktop/bun.lock desktop/bunfig.toml ./desktop/
RUN cd desktop && bash -lc 'for a in 1 2 3; do bun install --frozen-lockfile && exit 0; rm -rf /root/.bun/install/cache; echo "[h5 desktop] retry $a" >&2; done; exit 1'

# 构建阶段照抄上游的全量 COPY，尽量少偏离；vendor 立即删掉只为省 I/O，这层反正会被丢弃。
COPY --from=dataagent . .
RUN rm -rf desktop/vendor

RUN cd desktop && bun run build && test -f /app/desktop/dist/index.html
RUN mkdir -p /opt/dataagent/bootstrap-data \
  && cd desktop && bun run ./scripts/export-bootstrap-data.ts --target non-desktop --output /opt/dataagent/bootstrap-data

# =============================================================================
# stage 4: runtime —— 最终镜像，只捡运行期真正要的
# =============================================================================
FROM runtime-base AS runtime

ARG IMAGE_VERSION=poc
ARG DATAAGENT_VERSION=unknown

# --- 上游 Dockerfile 的运行期 ENV ---
ENV DATA_AGENT_PROVIDER_BASE_URL= \
    DATA_AGENT_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_TELEMETRY=1 \
    DATA_AGENT_H5_DIST_DIR=/app/desktop/dist \
    DATA_AGENT_TRUST_INTERNAL_PROXY=1 \
    DATA_AGENT_DOCKER_RUNTIME=1 \
    DATA_AGENT_TIMEZONE=Asia/Shanghai \
    DATA_AGENT_HTTPS_PORT=3457 \
    DATA_AGENT_TLS_CERT_PATH=/app/https/ssl_cert.pem \
    DATA_AGENT_TLS_KEY_PATH=/app/https/ssl_private.key \
    HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy=

# --- StaffOS 平台接入：root 运行 + 数据落 /root，与其余三个引擎一致 ---
ENV HOME=/root \
    DATA_AGENT_DATA_DIR=/root \
    DATA_AGENT_HOME_DIR=/root \
    DATA_AGENT_CONFIG_DIR=/root/.data-agent \
    AGENT_CONFIG_DIR=/root/.data-agent \
    DATA_AGENT_DEFAULT_WORKSPACE=/root/.data-agent/workspace \
    SERVER_PORT=3456 \
    SERVER_HOST=0.0.0.0

WORKDIR /app
USER root

# 源码：只要服务端真正 import 到的。stubs/ 与 tsconfig.json 必须成对带上——
# tsconfig 的 paths 把 color-diff-napi 映射到 stubs/，bun 运行期照这个解析。
COPY --from=dataagent package.json bun.lock bunfig.toml tsconfig.json preload.ts ./
COPY --from=dataagent src ./src
COPY --from=dataagent bin ./bin
COPY --from=dataagent stubs ./stubs
COPY --from=dataagent adapters ./adapters
COPY --from=dataagent scripts/docker-entrypoint.sh /usr/local/bin/dataagent-entrypoint

# 依赖与构建产物：node_modules 来自 deps-prod（无 devDependencies），
# dist 与 bootstrap-data 来自 h5-builder（desktop/node_modules 与 vendor 都不跟过来）。
COPY --from=deps-prod /app/node_modules ./node_modules
COPY --from=deps-prod /app/adapters/node_modules ./adapters/node_modules
COPY --from=h5-builder /app/desktop/dist ./desktop/dist
COPY --from=h5-builder /opt/dataagent/bootstrap-data /opt/dataagent/bootstrap-data

RUN --mount=type=secret,id=dataagent_tls_cert,required=true \
    --mount=type=secret,id=dataagent_tls_key,required=true \
  install -d -m 0750 -o dataagent -g dataagent /app/https \
  && install -m 0444 -o dataagent -g dataagent /run/secrets/dataagent_tls_cert /app/https/ssl_cert.pem \
  && install -m 0400 -o dataagent -g dataagent /run/secrets/dataagent_tls_key /app/https/ssl_private.key

# --- StaffOS bridge（取自默认上下文 = staffos 仓库根）---
COPY bridges/dataagent/src/ /app/adapters/staffos/
COPY artifacts/dataagent-image/inject-staffos-adapter.js /opt/staffos/inject-staffos-adapter.js
COPY artifacts/dataagent-image/docker-entrypoint.sh /opt/staffos/docker-entrypoint.sh

# bin/dataagent 必须一起做 CRLF 规范化：上游 .gitattributes 只给 *.sh 定了 eol=lf，
# 这个文件没扩展名，落到 `* text=auto`，在 Windows 检出上就是 CRLF。上游 Dockerfile 只
# chmod +x 没规范化——他们的 CI 跑在 Linux 上，检出本来就是 LF，所以碰不到。
# 而引擎的就绪自检对 cli 只做 stat + access、不执行，坏了也是 ready，要到真正拉起
# CLI 子进程时才炸成 `env: 'bash\r': No such file or directory`。
RUN sed -i 's/\r$//' /opt/staffos/docker-entrypoint.sh /usr/local/bin/dataagent-entrypoint /app/bin/dataagent \
  && chmod +x /opt/staffos/docker-entrypoint.sh /usr/local/bin/dataagent-entrypoint /app/bin/dataagent \
  && echo "${IMAGE_VERSION}" > /opt/staffos/.dataagent-version \
  && echo "${DATAAGENT_VERSION}" > /opt/staffos/.dataagent-upstream-version \
  && test -f /app/adapters/common/ws-bridge.ts \
  && test -f /app/adapters/staffos/index.ts \
  && test -x /opt/dataagent/python-runtime/bin/python3 \
  && test -x /opt/dataagent/tools/node/bin/node \
  && test -x /opt/dataagent/tools/bun/bin/bun \
  && test -f /app/bin/dataagent \
  && test -f /app/desktop/dist/index.html \
  && test -d /app/node_modules \
  && test ! -d /app/node_modules/vitepress \
  && test ! -d /app/node_modules/mermaid \
  && test ! -d /app/desktop/node_modules \
  && test ! -d /app/desktop/vendor

EXPOSE 3456 3457
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=4 \
  CMD /opt/dataagent/tools/bun/bin/bun -e "const r = await fetch('http://127.0.0.1:3456/health/ready'); if (!r.ok) process.exit(1)"
ENTRYPOINT ["/opt/staffos/docker-entrypoint.sh"]
