# dataagent-image

DataAgent的平台镜像：在**上游业务镜像之上薄薄叠一层** StaffOS
bridge 与平台接入配置。

先配置所需的上游镜像与补丁目标路径，见[公开源码版部署说明](../../docs/guides/public-setup.md)。

```bash
./artifacts/build.sh dataagent --version 1.4.8
```

产物：`registry.example.com/staffos/staffos-dataagent:v1.4.8`

## 分层

| 层 | 来源 | 内容 |
|----|------|------|
| base | `upstream/data-agent-base` | Bun / Node / Python 运行时、officecli、ripgrep、liteparse |
| 业务 | `upstream/data-agent` | DataAgent 本体、H5 前端、TLS 证书 |
| **本层** | 本目录 | bridge、entrypoint、adapters.json 注入脚本 |

刻意保持薄：技能依赖、沙箱依赖、字体这些都属于上游 base 的职责，在这里重复装
只会两边漂移。上游缺什么应该推动上游补，而不是在派生层打补丁。

## 与上游的三处偏离

**1. 以 root 运行，数据目录改到 `/root/.data-agent`**

上游数据目录由所选镜像决定。原接入方案的 entrypoint 用 gosu 降权到
`dataagent(10001)`。平台对不上这套：

- `app/services/nfs_mount.py` 的 `PodFS` / `DockerFS` 把所有相对路径拼在 `/root/` 下，
  三个既有引擎的数据目录也都是 `/root/.<engine>`；
- 平台是以 root 走 `kubectl exec` 写技能与配置文件的，降权后引擎改不动这些文件。

因此本镜像覆盖 `AGENT_CONFIG_DIR` / `DATA_AGENT_DATA_DIR` / `DATA_AGENT_HOME_DIR`
并使用自己的 entrypoint（不进上游的 gosu 分支）。上游 entrypoint 里的目录准备与
PATH 拼装在本目录的 `docker-entrypoint.sh` 中有等价实现，上游那部分变了要同步。

> **这条偏离的代价，实测踩过一次。** 不复用上游 entrypoint，就得连它设的
> `DATA_AGENT_{NODE,PYTHON,OFFICECLI,LITEPARSE,RIPGREP,BUN}_PATH` 一起接过来。
> 引擎的就绪自检（`docker-runtime/runtimeReadiness.ts` 的
> `executableCheck`）是 `stat` + `access` 走文件系统解析、**不查 PATH** 的：漏设
> `DATA_AGENT_PYTHON_PATH` 时兜底值是裸名 `python3`，相对 `cwd=/app` 解析成
> `/app/python3`，于是 `PYTHON_UNAVAILABLE` → `/health/ready` 恒 503 →
> `DockerRuntimeLifecycle.prepare()` 抛错把 server 一起带崩。PATH 里有 python3
> 也救不了，因为它压根不查 PATH。
>
> 现在 Dockerfile 用 `test -x` 把 python3 / node / bun 三个绝对路径和
> `/app/bin/dataagent` 钉在构建期，上游挪目录会当场 build 失败。**同步上游时，
> `scripts/docker-entrypoint.sh` 的 export 段要逐行比对，不能只看目录准备那部分。**

**2. bridge 作为 IM Adapter 落在 `/app/adapters/staffos/`**

这样 bridge 能用相对路径 import 隔壁的 `adapters/common`（ws-bridge、心跳、
会话恢复、串行队列），与 feishu / wechat / dingtalk 三个 adapter 完全同构。
Dockerfile 里有 `test -f /app/adapters/common/ws-bridge.ts` 的构建期断言，
上游挪动该目录时构建会当场失败，而不是等实例跑起来才发现。

**3. 构建期改写 `providerRequestHeaders.ts`，让模型请求带上平台会话键**

`patch-session-key-header.js` 在 `docker build` 时给
`llm-runtime/applyModelProviderRequestHeaders()` 追加一个
`x-staffos-session-key` 头，取值是当前工作目录（`CALLER_DIR`，取不到退 `cwd`）
的最后一段路径 —— bridge 的 `resolveWorkDir` 把每个会话的 workDir 定为
`<workspace 根>/<平台会话键>`，所以那一段就是会话键。

这是「细粒度日志审计」能从会话钻到每一次模型请求的唯一一跳：真正发请求的是引擎
spawn 出来的 CLI 子进程，bridge 不在那条链路上，llm-proxy 只看得见请求头。没有这个头，
审计只能拿「实例 + 轮次时间区间」反推归属，同一智能体并发服务多路对话时就不可信了。
详见 细粒度日志审计 §6.1。

之所以改在这里而不是上游：上游 DataAgent 仓库不归本项目改。上游镜像发的是未打包的
TypeScript、由 bun 直接跑，所以改源码即生效。

两点必须知道：

- 只有末段长得像平台会话键（`uuid` 或 `dispatch-uuid`）才注入。会话键不合规时
  bridge 会退回 workspace 根目录，那时末段是普通目录名，注入它等于往审计里灌垃圾。
- **锚点对不上直接让 build 失败**。补丁先比对上游那个函数的原样实现。静默不生效的
  症状是「审计里所有调用都归不了位」，那要到线上排查时才发现。上游动了这个函数就
  跟着改补丁 —— 这个契约在 `bridges/dataagent/tests/session.test.ts` 里也钉了一道。

## 端口与探针

| 项 | 取值 | 说明 |
|----|------|------|
| `gateway_port` | 3456 | 上游默认端口，与 18789 / 8642 / 8088 无冲突，不必改 |
| `health_probe_path` | `/health` | `RuntimeHealthController` 在鉴权中间件之前处理，免票 |
| `readiness_probe_path` | `/health/ready` | 同上，503 表示未就绪 |

**不要**把探针指向 `/api/status`：它不在 `PUBLIC_AUTH_ROUTES` 里
（`auth/authPolicy.ts`），开了产品鉴权会 401，探针会误判实例已死。

## 沙箱

DataAgent 当前版本用的是 Null Sandbox Runtime（`src/utils/sandbox/sandbox-adapter.ts`
的 `isSupportedPlatform()` 恒为 false，`getSandboxUnavailableReason()` 明说
「当前版本未内置命令沙箱后端」）。所以 `RuntimeSpec.needs_userns_sandbox = False`，
容器无需放开默认 seccomp。上游哪天接上真实沙箱后端，这一项要重新评估。

### `IS_SANDBOX=1` 是干什么的

跟上面的 Null Sandbox 无关，是给**审批档位**用的。「自动执行」（`approval_level=off`）
映射到引擎的 `bypassPermissions`，引擎用 `--dangerously-skip-permissions` 起 CLI；
CLI 的 `src/setup.ts` 对「root + 带这个 flag」有一道 `process.exit(1)` 的硬门，
`IS_SANDBOX=1` 是上游为容器场景留的出口。本镜像必须 root 运行（见「与上游的两处偏离」），
不设它的话选「自动执行」的效果是 CLI 起不来，而不是放行。

## bridge 改动必须重建镜像

**镜像 tag 跟的是上游 DataAgent 版本（如 `v1.4.8`），不是 bridge 的版本。**
`bridges/dataagent/` 改了而 tag 不变，重新 build 出来的仍叫同一个 tag，部署侧很容易
继续用着旧的。

2026-09-07 实机踩过一次：审批档位三档全部不生效，排查到最后是部署镜像里的
`channel.ts` 根本没有 `applySessionConfig` / `mapApprovalLevel`，`sessionControl.ts`
文件都不存在——`approval_level` 帧解析出来没人消费（修它的是 `5ba6701b`，2026-09-04）。
前端、后端、隧道全都传对了，丢在最后一跳。

排查这类「平台侧代码明明有」的问题，先进容器核对实际代码：

```bash
docker exec <容器> sh -c 'ls /app/adapters/staffos/; grep -c applySessionConfig /app/adapters/staffos/channel.ts'
```

### 重建之后怎么让已有实例换上新镜像

`build.sh` 只是把新镜像推到 registry，已经跑起来的实例不会自己更新。平台里的入口有两处：

| 入口 | 位置 | 适用 |
|---|---|---|
| 智能体设置 → 工作引擎 → **重新部署** | 单个智能体 | 版本号不变、镜像内容变了（bridge 改动就属于这种） |
| 管理端 → 智能体 → 卡片上的重新部署图标 | 逐个点，可连着刷 | 一次发布要更新多个实例 |

两条路都会**强制重新拉取镜像**（`force_pull`）。这一点是必需的：同 tag 时 docker 的
`compose up -d` 看不出差异是个 no-op，k8s 非 `latest` tag 默认 `IfNotPresent`，
节点上有同名镜像就直接复用——不强制拉，重建了也还是旧镜像。

版本号真的变了时走同一页的「更新版本」，那条路只能换到**别的** tag。

客居实例（只有 qwenpaw 有）没有自己的容器，不支持单独重新部署，要对宿主智能体操作。

## 启动顺序

```
docker-entrypoint.sh
  ├─ 导出 DATA_AGENT_* / STAFFOS_* 环境变量，生成 adapter 鉴权 token
  ├─ mkdir 数据目录
  ├─ node inject-staffos-adapter.js   # 平台身份写进 adapters.json
  ├─ bun run src/server/index.ts &       # 引擎后台
  └─ exec bun run /app/adapters/staffos/index.ts   # bridge 顶前台
```

bridge 会先轮询 `/health/ready` 等引擎起来，再同步模型配置、连 tunnel。
bridge 退出即容器退出，交给编排层重启。

## 退出顺序

SIGTERM 只送给 PID 1，也就是 bridge。引擎是它的子进程，**信号不会自己传过去**，
所以转发由 bridge 负责（entrypoint 把 pid 放在 `DATA_AGENT_SERVER_PID` 里）：

```
SIGTERM → bridge
  ├─ 停引擎定时任务巡检
  ├─ 不再接新 chat.request
  ├─ 对在跑的会话发 stop_generation，并回 chat.response.error   # run 不会卡在 running
  ├─ 等这些帧真正出网（socket 缓冲清空）
  ├─ kill -TERM <DATA_AGENT_ADAPTER_PIDS>，等它们退出   # IM 入口先关
  ├─ kill -TERM <DATA_AGENT_SERVER_PID>，等它退出
  └─ exit 0
```

IM adapter 排在引擎前面：它们是入口，还活着就可能再往引擎投一轮，而引擎那边已经
在收尾了。多个 adapter 并发等而不是逐个等——串行的话第一个慢下来就把整份预算吃光。

## IM 渠道

容器里跑着的进程不止两个：`enabled` 的 IM adapter 各占一个。

```
PID 1  bridge（/app/adapters/staffos/index.ts）
  ├─ DataAgent server（/app/src/server/index.ts）
  ├─ feishu adapter（/app/adapters/feishu/index.ts）      # 配了才有
  └─ dingtalk adapter（/app/adapters/dingtalk/index.ts）  # 配了才有
```

拉哪些由 `list-enabled-adapters.js` 读 `adapters.json` 决定：`enabled` 为真、且必填
凭证齐全的才拉。**`enabled` 是平台自己的约定字段**——上游的 adapter 不读它，一旦被
拉起就按配置连上去，所以「关掉一个渠道」只能是「下次启动不再拉起」，改完要重启容器。

凭证不全的不拉：adapter 自己会打一行 Missing 然后退出，拉起来只是在日志里刷失败。

IM 会话的工作目录由 `DATA_AGENT_ADAPTER_DEFAULT_WORK_DIR` 指定（默认即
`DATA_AGENT_DEFAULT_WORKSPACE`）。不给的话 adapter 会退到 `cwd`，也就是 `/app`
——IM 会话的文件会写进镜像自己的目录里。

**这里曾经有一个从未生效的 `trap terminate TERM INT`**：它写在 `exec` 之前，而 exec
会用 bridge 替换掉 shell 进程，trap 随之消失。现在改由 bridge 转发。

两段等待共用一份 9 秒预算（`STAFFOS_SHUTDOWN_BUDGET_MS` 可调）。按 `docker stop`
默认的 10 秒宽限期定；K8s 的 `terminationGracePeriodSeconds` 默认 30 秒，更宽松。
分段各设上限不行——8 秒排水加 5 秒等引擎叠起来就越过 docker 的默认宽限期了。

实测空载退出约 1.6 秒。

**判断引擎是否退出不能只用 `kill(pid, 0)`**：bridge 是 PID 1 且没有 `waitpid`，
引擎退出后会留成僵尸进程，而僵尸对 `kill(pid, 0)` 照样返回成功。所以读
`/proc/<pid>/stat` 的状态位，`Z` 视为已退出。踩过一次：实测引擎几百毫秒就退完了，
却因为这个硬等满 5 秒。
