---
name: mermaid-diagram
description: >
  Author and render Mermaid diagrams — flowcharts, sequence diagrams, state machines,
  ER diagrams, Gantt charts, mindmaps and class diagrams. Use this skill whenever the task
  involves expressing a process, a structure, a timeline or a set of relationships as a
  picture: "画个流程图", "把架构画出来", "时序图", "脑图", "甘特图", "state machine",
  "draw the flow". Default to emitting Mermaid source text, which renders natively in the
  workbench and in most markdown viewers; only produce SVG/PNG files when the user
  explicitly needs an image asset.
description_zh: "Mermaid 图表编写与渲染"
description_en: "Author and render Mermaid diagrams (flowchart, sequence, ER, gantt, mindmap)"
version: 1.0.0
license: Apache-2.0
metadata:
  version: "1.0.0"
  category: visualization
  author: HKUDS
  upstream: "https://github.com/HKUDS/CLI-Anything/tree/main/skills/cli-anything-mermaid"
  upstream_license: "Apache-2.0"
  note: "改写自上游 cli-anything-mermaid，补充了「优先输出源码、渲染为可选」的用法，并把渲染从 mermaid.ink 换成本地 mmdc"
  requires:
    npm_global: ["@mermaid-js/mermaid-cli"]
triggers:
  - mermaid
  - 流程图
  - 时序图
  - 状态机
  - 架构图
  - 脑图
  - 思维导图
  - 甘特图
  - ER图
  - flowchart
  - sequence diagram
---

# mermaid-diagram

用 Mermaid 把流程、结构、时间线和关系表达成图。

## 两种交付方式，默认选第一种

| 方式 | 何时用 | 依赖 |
| --- | --- | --- |
| **输出 Mermaid 源码**（默认） | 图要嵌进回复、文档、知识库 | 无 |
| 渲染成 SVG / PNG 文件 | 用户明确要图片文件（贴 PPT、发邮件） | `mmdc`，镜像已预装 |

工作台和绝大多数 markdown 渲染器都能直接渲染 ` ```mermaid ` 代码块，所以**先给源码**。
只有当用户说「导出成图片」「我要个 png」这类明确诉求时，才走渲染。

## 常用图类型

```mermaid
graph TD
  A[开始] --> B{判断}
  B -->|是| C[分支一]
  B -->|否| D[分支二]
  C --> E[结束]
  D --> E
```

| 场景 | 用哪种 | 起手式 |
| --- | --- | --- |
| 业务流程、判断分支 | 流程图 | `graph TD` / `graph LR` |
| 多方交互、接口调用 | 时序图 | `sequenceDiagram` |
| 状态流转、审批流 | 状态图 | `stateDiagram-v2` |
| 数据表关系 | ER 图 | `erDiagram` |
| 排期、里程碑 | 甘特图 | `gantt` |
| 概念脉络、知识拆解 | 脑图 | `mindmap` |
| 类与继承关系 | 类图 | `classDiagram` |

## 写图的规则

**节点文字用中文，节点 ID 用英文。** 中文 ID 在部分渲染器里会出问题：

```
graph TD
  check{资料齐全?}      -- 不要这样
  check{资料齐全?}      -- ID 用 check，文字放括号里，正确
```

**含特殊字符的文字必须加引号。** 括号、冒号、引号、`#` 都会破坏语法：

```
A["处理失败（超时）"] --> B["重试: 最多 3 次"]
```

**分支必须写全。** 判断节点至少两条出边，且每条都要有标签。只画主路径的流程图没有价值 ——
读图的人要看的恰恰是异常怎么走。

**一张图讲一件事。** 超过 20 个节点就该拆成两张，或者把细节收进子图（`subgraph`）。

## 渲染成图片

`mmdc`（mermaid-cli）在本机跑无头 Chromium 渲染，**源码不出网**，内网环境同样可用。

把源码写进 `.mmd` 文件，再渲染：

```bash
mmdc -i /tmp/d.mmd -o /tmp/out.svg -p /opt/qwenpaw/puppeteer-config.json
```

要点：

- **`-p /opt/qwenpaw/puppeteer-config.json` 不能省。** 容器以 root 运行，缺了它 Chromium 的
  沙箱起不来，渲染直接失败
- 换 `-o xxx.png` 出位图，`-o xxx.pdf` 出 PDF，格式由扩展名决定
- 深色背景加 `-t dark -b transparent`
- 路径一律用绝对路径
- 渲染完确认文件真的存在且非空再说成功；失败时**如实告知并回退到给源码**，不要谎称已生成

## 语法出错时

Mermaid 报错信息很短，多半是这几种：

1. 节点文字里有未转义的特殊字符 → 加双引号
2. 箭头写错（`->` 不是 `-->`）
3. 图类型声明与语法不匹配（用 `graph` 的语法写 `sequenceDiagram`）
4. 缩进不一致 —— `mindmap` 和 `gantt` 对缩进敏感

改完重新验证一遍，不要把没验证的源码当成品交出去。
