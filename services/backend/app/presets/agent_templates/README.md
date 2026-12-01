# 智能体模板预设

平台内置的智能体模板（AgentTemplate Spec v1），启动时由 `app/startup/seed.py::seed_agent_templates`
幂等写入 `instance_templates` 表，`author=platform`、`org_id=NULL`、`visibility=public`。

设计文档：`docs/智能体模板系统设计.md`
Spec 定义：`app/schemas/agent_template_spec.py`

## 目录约定

```
agent_templates/
  <slug>.json          模板 Spec
  <slug>/*.md          人设正文，被 Spec 的 persona_files 以 "@<slug>/<file>.md" 引用
```

`persona_files` 里以 `@` 开头的值是**文件引用**，seed 时读取该文件内容并内联；不以 `@` 开头则视为
内容字面量。这样同一份人设可以被多个引擎复用（例如 qwenpaw 的 `PROFILE.md` 与 openclaw 的
`IDENTITY.md` 指向同一个 `profile.md`），不必复制粘贴。

## 人设文件写在哪

各引擎从**智能体工作区根目录**读人设 markdown，文件名不同：

| 引擎 | 加载的文件 | 依据 |
| --- | --- | --- |
| qwenpaw | `AGENTS.md` / `SOUL.md` / `PROFILE.md` | `config.py` 的 `system_prompt_files` 默认值 |
| openclaw / hermes | `SOUL.md` / `IDENTITY.md` / `AGENTS.md` | 与 `CoreFilesTab` 的核心文件清单一致 |

QwenPaw 侧的语义分工（源自 `agents/prompt.py` 的文档字符串）：

- `AGENTS.md` —— 工作流、规则、指南
- `SOUL.md` —— 核心身份与行为准则
- `PROFILE.md` —— 身份与用户资料，其中 `## 身份` 段落会被引擎读成 agent 的 description

只允许写 markdown。`agent.json` / `skill.json` 含渠道密钥、模型指向与技能启停状态，
由平台按实例下发，模板一律不许覆写（Spec 层已做校验）。

## 收掉不该有的工具

Spec 的 `tools.deny` 声明这个角色**不该拿到**的引擎内置工具，部署末尾由
`agent_template_service._apply_tools` 落到实例上（qwenpaw 写进 `agent.json` 的
`tools.builtin_tools`，下一轮对话生效）。

只声明要关的，不写白名单——内置工具清单随引擎版本增长，白名单每升一次引擎就会漏掉新工具。

这个字段存在的理由是**提示词管不住工具**。通用助手的人设里写着「专业的活交给专业智能体」，
但只要 `submit_to_agent` / `spawn_subagent` 还摆在手边，它就会在自己的沙箱里派生一个临时
agent、发一句「你是数据分析师」，然后把活干完——那个 agent 不是平台上的 AI 员工，没有对应
的技能与知识库，产出不进共享文件区，也不过交付核查。要它不做，就得把工具收走。

存量实例不会因为模板升版而重新 apply（`apply_spec_to_instance` 只在部署流水线末尾跑），
内置智能体那批由后端启动时的 `builtin_agents.enforce_template_tool_denies` 补齐：
读回实例当下的禁用集再取并集，**只关工具、不开工具**，因此每次启动都跑也安全。

## 收掉不该有的引擎技能

`engine_skills.deny` 是同一条边界的另一面：`tools.deny` 关工具，它关**引擎自带技能**
（skill_pool 里那些 SKILL.md）。技能照样能把模型引到不该走的路上 ——
`multi_agent_collaboration` 那份就明写「用户明确要求调用其他 agent 时优先按要求执行」，
紧接着教它去调 `qwenpaw agents chat`，把任务点对点投给同宿主的其他 agent，绕开平台的群、
共享文件区与交付核查。

落地同样在启动时补齐：`builtin_agents.enforce_template_skill_denies` 读回实例当下的禁用集
再取并集，**只关技能、不开技能**。

**它只对已装进 workspace 的技能有效**（引擎的 `resolve_effective_skills` 只认 workspace
的 `skill.json`，清单里没有的名字不会被创建出来）。平台建 qwenpaw agent 时传的是空技能
列表，所以多数部署里这些技能根本没装 —— 这一档是面向未来的防御。真正每轮都生效的是
`dispatch/orchestrator._SELF_PLATFORM_RULES`：它随每次委派下发，比磁盘上的人设更硬。

**人设文件同理不会重下发**：`agents.md` 里新加的红线只对新建实例生效，存量实例靠上面那段
每轮注入兜住。

## 版本与升级

seed 的幂等规则：

- 库中无同 slug 记录 → 插入
- 有记录且 `author == "platform"` 且预设 `version` 高于库中版本 → 覆盖
- 有记录但 `author != "platform"`（用户派生过）→ 跳过，不动用户的东西

改了模板内容记得**同时提升 `version`**，否则不会下发。
