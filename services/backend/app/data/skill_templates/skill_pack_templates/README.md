# Skill Templates

## 状态

**配置 `SEED_SKILLS=true`（默认）时，后端启动自动从本地模板导入种子技能到数据库。**

- 幂等：slug 已存在时自动对比并更新 manifest 字段；name/tags 等用户可自定义字段不覆盖
- 关闭：设置 `SEED_SKILLS=false` 后重启即可跳过导入

本目录 JSON 文件作为本地 seed 数据源。

## 目录结构

```
skill_pack_templates/
├── README.md
├── mcp_blackboard_tools.json        # 黑板工具技能（任务/目标/帖子 CRUD + 工作循环）
├── mcp_performance_reader.json      # 效能数据读取技能
├── mcp_proposals.json               # 提案/审批技能
├── mcp_skill_discovery.json         # 技能发现/安装技能
├── mcp_shared_files.json            # 共享文件管理技能
├── meta_skill_ai_hc.json            # AI HC 招聘元技能
├── meta_skill_reorg.json            # 自组织重构元技能
├── meta_skill_culture.json          # 团队文化元技能
├── meta_skill_self_improve.json     # 自我改进元技能
├── meta_skill_innovation.json       # 创新探索元技能
├── meta_skill_akr_decomposer.json   # AKR 分解元技能（O -> KR -> Task）
├── content_topic_editor.json        # 自媒体选题编辑角色技能
├── content_writer.json              # 自媒体内容创作角色技能
├── content_reviewer.json            # 自媒体审核优化角色技能
├── content_distributor.json         # 自媒体分发运营角色技能
└── workflow_step_template.json      # 工作流步骤技能的 manifest 模板（不入库）
```

关联目录：`../skill_scripts/` 包含技能安装时部署到实例的 Python CLI 脚本。

## Manifest 字段说明

| 字段 | 说明 |
|------|------|
| `skill` | Skill 内容（name + content），安装时写入运行时的 skill 目录 |
| `tool_allow` | 工具白名单，安装时由运行时适配器（SkillInstallAdapter）注册到对应运行时的配置中 |
| `scripts` | Python 脚本字典 `{"filename.py": "content"}`（新版自包含格式）或文件名数组 `["filename.py"]`（旧版兼容，从 `skill_scripts/` 读取），安装时部署到实例。本目录的 JSON 模板为了简洁保持数组格式，启动时（Seed）会自动填充内容转为字典存入 DB。 |
| `runtime_config` | 运行时配置补丁，安装时由适配器浅合并到运行时配置文件（向后兼容旧字段名 `openclaw_config`） |

## 分类

| 类型 | 文件 | slug |
|------|------|------|
| 工具技能 | mcp_blackboard_tools.json | staffos-blackboard-tools |
| 工具技能 | mcp_performance_reader.json | staffos-performance-reader |
| 工具技能 | mcp_proposals.json | staffos-proposals |
| 工具技能 | mcp_skill_discovery.json | staffos-skill-discovery |
| 工具技能 | mcp_shared_files.json | staffos-shared-files |
| 元技能 | meta_skill_ai_hc.json | ai-hc-recruiter |
| 元技能 | meta_skill_reorg.json | self-reorg |
| 元技能 | meta_skill_culture.json | team-culture-concise |
| 元技能 | meta_skill_self_improve.json | self-improvement |
| 元技能 | meta_skill_innovation.json | innovation-scout |
| 元技能 | meta_skill_akr_decomposer.json | akr-decomposer |
| 角色技能 | content_topic_editor.json | content-topic-editor |
| 角色技能 | content_writer.json | content-writer |
| 角色技能 | content_reviewer.json | content-reviewer |
| 角色技能 | content_distributor.json | content-distributor |
| 模板 | workflow_step_template.json | -- |

> 注：slug 值（如 `staffos-skill-discovery`）保持不变，仅代码内部命名改为 skill。
