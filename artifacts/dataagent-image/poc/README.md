# DataAgent 自建镜像 PoC

验证一个问题：**不依赖 `registry.example.com`，能不能从 DataAgent 源码直接构建出可用镜像，
顺便把 5.6 GB 压下去。**

这是验证用的一次性产物，不是要替换 [../Dockerfile](../Dockerfile)。跑通并确认收益后，
再决定要不要把 DataAgent 引成子模块、把流程并进 `artifacts/build.sh`。

## 用法

```bash
./build-poc.sh --source /path/to/agent/dataagent
```

常用参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--source` | 必填 | DataAgent 源码目录，即 `agent/dataagent` |
| `--tag` | `dataagent-poc:local` | 产出镜像 tag |
| `--apt-mirror` | `https://mirrors.tuna.tsinghua.edu.cn` | 上游锁死的是 `http://`，只放行 443 的网络必须换 https |
| `--no-build-essential` | 关 | 省掉整套编译工具链（约 400 MB），代价见下文「未决问题」 |

TLS 证书默认从 `<source>/../doc/deploy/https/` 取（与上游 `build-docker-app.sh` 一致），
可用 `DATA_AGENT_TLS_CERT_BUILD_PATH` / `DATA_AGENT_TLS_KEY_BUILD_PATH` 覆盖。

## 验证结果

在 Windows + Docker Desktop 29.6.1 上跑通，`linux/amd64`：

| 项 | 结果 |
|---|---|
| 镜像体积 | **1.22 GB**（现网派生自上游成品镜像的版本是 5.6 GB） |
| harbor 依赖 | 无。全程只用 daocloud / 清华 / npmmirror 三个公共源 |
| 工具链自检 | bun 1.3.14、node v22.23.1、npm 10.9.8、Python 3.12.11、rg 15.1.0、lit 2.1.1、officecli 1.0.143 全部可执行 |
| `/health/ready` | 200，8 项检查（workspace / data / config / home / cli / node / python / bun）全 OK |
| H5 托管 | `GET /` 返回 index.html |
| 启动日志 | 无 error / warning |

最终镜像里最大的几层：`desktop/dist` 152 MB、根 `node_modules` 52 MB、
`adapters/node_modules` 35 MB，其余是 base（apt 基础包 + 解包后的运行时）。

## 过程中挖出来的两个真问题

都不是环境问题，是上游 Dockerfile 里被现有构建方式掩盖掉的隐式依赖：

**1. desktop 构建隐式依赖根 `node_modules`。**
`desktop/src/features/assistant/themePackages.ts` import 了 `@zip.js/zip.js`，
而这个包只在**根** `package.json` 里，desktop 自己没有。上游靠 `COPY . .` + 先跑根
`bun install`，让 node 从 `/app/desktop` 向上查到 `/app/node_modules` 才解析得到。
拆多阶段时如果只装 desktop 依赖，`tsc -b` 直接 TS2307 失败。

**2. `bin/dataagent` 在 Windows 检出上是 CRLF，上游没做规范化。**
上游 `.gitattributes` 给 `*.sh` 定了 `eol=lf`，但这个文件没扩展名，落到 `* text=auto`，
Windows 检出即 CRLF。上游 `Dockerfile` 只 `chmod +x` 没 `sed`——他们 CI 在 Linux 上，
检出本来就是 LF，碰不到。

这条特别值得记：引擎的就绪自检（`runtimeReadiness.ts`）对 cli 只做 stat + access、
**不执行**，所以坏了照样 `/health/ready` 200 ready，要到真正拉起 CLI 子进程时才炸成
`env: 'bash\r': No such file or directory`。本 PoC 已在 runtime stage 补上规范化。

## 和上游构建的对应关系

上游是两步：`Dockerfile.base` 出 base 镜像推 harbor，`Dockerfile` 再 `FROM` 它。
本 PoC 把两步合成一个多阶段 Dockerfile，`docker build` 一次出结果：

| 本文件 stage | 对应上游 | 干什么 |
|---|---|---|
| `runtime-base` | `Dockerfile.base` | apt 基础包 + 解包 `desktop/vendor` 里的 bun/node/python/officecli/ripgrep/liteparse |
| `deps-prod` | `Dockerfile` 的 root/adapters `bun install` | 只装生产依赖 |
| `h5-builder` | `Dockerfile` 的 desktop 构建段 | 出 `desktop/dist` 与 `bootstrap-data` |
| `runtime` | `Dockerfile` 尾段 + 本仓 `../Dockerfile` | 最终镜像：捡运行期要的 + 叠 StaffOS bridge |

两个构建上下文：默认上下文是 staffos 仓库根（取 `bridges/dataagent`、
`artifacts/dataagent-image`），`--build-context dataagent=<path>` 指向 DataAgent 源码。
所以 bridge 和引擎源码各自留在自己仓库里，不用互相拷贝。

## 相对上游改了什么

四处，都是瘦身：

**1. `desktop/vendor` 改 bind mount。** 上游 `Dockerfile.base` 用 6 条 `COPY` 把 vendor
（637 MB，含 darwin / windows / arm64 三套用不到的平台）塞进 `/tmp`，最后一条 `RUN` 再 `rm -rf`。
删除发生在后续层，那 6 个 COPY 层永久留在镜像里。改成 `RUN --mount=type=bind` 后归档只在
构建期可见，不产生层。

**2. `bun install` 加 `--production`。** 上游三处 install 都装全量。root 的
`vitepress` / `mermaid` / `vue` 只给 `docs:build` 用——我 grep 过 `src/` 和 `bin/`，
没有任何 import，裁掉是安全的。

**3. desktop 的 devDependencies 关在 `h5-builder` 层。** `electron` + `electron-builder`
是 desktop 打包用的，H5 构建（`tsc -b && vite build`）根本不需要 electron 二进制，
所以顺手加了 `ELECTRON_SKIP_BINARY_DOWNLOAD=1`——既省体积，也少一个跨境下载的失败点。
最终镜像只从这一层取 `desktop/dist` 和 `bootstrap-data`。

**4. runtime 层白名单式 COPY。** 不再 `COPY . .`，只取 `src/ bin/ stubs/ adapters/` 和几个
根配置文件。`desktop/public`（128 MB，其中 124 MB 是 assistant-themes，且解包资源和
`.datheme` 包各存了一份）不进最终镜像——它的内容已经被 vite 复制进 `dist` 了。

> `stubs/` 和 `tsconfig.json` 必须成对带上：tsconfig 的 `paths` 把 `color-diff-napi`
> 映射到 `stubs/color-diff-napi.ts`，bun 运行期照这个解析。少一个就是运行时报错。

## 构建期的断言

`runtime` stage 末尾抄了现网 Dockerfile 的做法，把「要到部署才看得见」的失败提前到构建期：

- 上游路径类：`/opt/dataagent/{python-runtime,tools/node,tools/bun}` 与 `/app/bin/dataagent`
  —— 引擎的 `runtimeReadiness.ts` 是 stat + access 走文件系统、不查 PATH 的，
  少一个就是 `/health/ready` 恒 503
- bridge 类：`/app/adapters/common/ws-bridge.ts`、`/app/adapters/staffos/index.ts`
- **瘦身回归类**：`node_modules/vitepress`、`node_modules/mermaid`、`desktop/node_modules`、
  `desktop/vendor` 必须不存在。哪天有人手滑把 `--production` 去掉或改回 `COPY . .`，
  构建直接失败，而不是悄悄胖回 5 GB

## 已知的粗糙处

- **构建上下文传输 ~1.3 GB。** 两个上下文各传一遍 `desktop/vendor`：一次给 `runtime-base`
  的 bind mount，一次是 `h5-builder` 的 `COPY . .`（`dataagent/.dockerignore` 没排 vendor）。
  本机实测每次约 80 秒 × 2。要治的话把 vendor 拆成独立的第三个 build context
  （`--build-context dataagent-vendor=<src>/desktop/vendor`），再让 `dataagent` 上下文排掉它。
- **`node-pty` 的 install script 在 h5-builder 里报错退出。** 不影响构建——它只给 Electron
  终端用，H5 构建不碰。但日志里会有一行红字，别当成真失败。
- **版本宏是 `999.0.0-local`。** `preload.ts` 读 `DATA_AGENT_LOCAL_VERSION`，上游 Dockerfile
  也没设，所以这跟现网行为一致、不是本 PoC 的回归。自建之后可以顺手把真实版本号注进去。

## 未决问题

- **`build-essential` 能不能删。** 约 400 MB。如果技能允许运行期 `pip install` 编译型包
  就得留。`--no-build-essential` 可以量化差值，但要不要真删得先确认技能侧的用法。
- **H5 要不要留。** staffos 场景下会话渲染走平台工作台，DataAgent 自带的 H5 界面可能
  完全用不到。真不用的话 `desktop/dist` 那一层也能省，但得先确认没有别的入口依赖它。
- **TLS 私钥的耦合。** 目前照上游做法从 `agent/doc/deploy/https/` 取证书和私钥（两个文件都
  已提交在上游仓库里，尽管该目录的 README 写的是私钥「不进入 Git」）。自建之后更合理的做法
  是自己签一张，或者干脆确认 staffos 场景只用 3456 的 HTTP、把 HTTPS 整段去掉。
