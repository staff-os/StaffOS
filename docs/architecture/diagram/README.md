# 架构讲解配图

本目录保存[架构与代码导读](../README.md)的讲解图片。每张图只说明一个主要问题，正文会解释读图顺序与省略的细节。

- `.svg` 是可编辑的矢量原稿，放大后仍清晰；不依赖网络字体或外部图片。
- 同名的 `@2x.png` 是双倍分辨率版本，供 Markdown 和其他文档工具直接显示。
- 配色统一采用白底、黑灰文字及少量柔和色块。箭头表示的含义以图内说明为准，不能把职责关系图当成部署网络图。

修改时先改 SVG，再更新对应 PNG，并检查中文文字、箭头和边距。正文采用相对路径引用图片，移动文件时需要同步修改引用。

| 配图 | 说明的问题 | 矢量原稿 | 高清图片 |
|---|---|---|---|
| 系统分层 | 从界面到数据，各层负责什么 | [SVG](layers.svg) | [PNG](layers@2x.png) |
| 工作台入口 | 为什么进入登录、设置或改密页面 | [SVG](workbench.svg) | [PNG](workbench@2x.png) |
| 请求与权限 | 确认身份之后，还要检查什么 | [SVG](control-plane.svg) | [PNG](control-plane@2x.png) |
| 员工部署 | 客居与独占实例走哪条分支 | [SVG](provisioning.svg) | [PNG](provisioning@2x.png) |
| 聊天时序 | 一句话怎样变成可追踪的执行 | [SVG](chat-sequence.svg) | [PNG](chat-sequence@2x.png) |
| 协作分派 | 什么时候澄清、自办或委派 | [SVG](collaboration.svg) | [PNG](collaboration@2x.png) |
| 知识检索 | 上传资料之后，为什么还要处理 | [SVG](knowledge.svg) | [PNG](knowledge@2x.png) |
| 模型凭证 | 平台和员工各用哪份 Key | [SVG](model-gateway.svg) | [PNG](model-gateway@2x.png) |
| 数据保存 | 后端重启后，哪些内容还能找到 | [SVG](data-lifetime.svg) | [PNG](data-lifetime@2x.png) |

总览还保留了[三条核心链路图](../system-flows.svg)，用于快速区分部署、聊天和模型调用。
