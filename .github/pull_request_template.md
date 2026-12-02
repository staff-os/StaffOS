## 改动说明

<!-- 做了什么、为什么。关联的设计文档或 issue -->

## 风险分级

<!-- 按改动触及的最高风险路径勾选，定义见 .github/instructions/code-review.instructions.md 第 1 节 -->

- [ ] Tier 3：鉴权、密钥、计费、发版部署
- [ ] Tier 2：模型与迁移、对外 API、bridge / plugin 协议、镜像、K8s 资源
- [ ] Tier 1：一般业务逻辑
- [ ] Tier 0：文档、注释、测试数据、样式微调

## 已验证

<!-- 具体到命令和结果，例如：uv run pytest tests/services/test_x.py 通过（12 项） -->

## 未验证及原因

<!-- 没跑的检查、无法在本地复现的场景、需要部署后才能确认的行为。没有就写「无」 -->

## 新增的豁免

<!-- 新增的 noqa / guard-ignore / eslint-disable / ignore_imports / 基线条目，逐条写理由。没有就写「无」 -->

## 上线与回滚

<!-- 是否需要迁移、配置变更、存量实例补发；出问题怎么回滚。不涉及就写「不涉及」 -->
