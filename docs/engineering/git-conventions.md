# Git 与社区贡献

## 分支与命名

- 分支使用 `<type>/<kebab-case-description>`。描述用 2 至 5 个英文词，使用小写、数字和连字符，如 `fix/deploy-env-serialize`。
- 常用分支前缀为 `feat`、`fix`、`refactor`、`chore`、`docs`、`perf`、`test`、`build`。纯格式改动用 `chore`，回退在原分支追加提交。主分支与发布分支分别使用 `main` 和 `release-<version>`。
- 提交信息和 PR 标题使用 `<type>(<scope>): <中文描述>`，scope 可省略。PR 标题概括全部改动。提交类型还包括 `style` 和 `revert`。
- 提交前检查消息，移除工具自动追加的 `Co-authored-by`。发现历史中已有该标签时说明情况，共享分支通过追加提交修正内容。禁止对共享分支强推，改写已发布历史须先取得明确授权。

## 提交

每个可独立验证和回滚的改动完成后，检查差异、运行适用的最小验证，再立即提交。改动共同实现一个不可拆分的目标时使用同一个提交。

1. 先用 `git status` 核对工作区和暂存区。
2. 只暂存本次任务的文件。共享文件混有其他人的改动时，只暂存自己修改的代码块。
3. 提交前查看暂存差异。避免使用 `git add .` 或 `git add -A`，排除本地环境配置、依赖目录和缓存。

## 社区 PR

1. 用 `gh pr diff <number>` 审阅完整差异，按[代码审查标准](../../.github/instructions/code-review.instructions.md)验证功能、边界和同源实现。
2. 在得到授权且贡献者允许维护者编辑时，可在贡献者分支追加修复提交。也可以从 `main` 拉新分支，用 `git cherry-pick <commit>` 保留原作者，再追加独立修复提交。避免用 `--no-commit` 重建贡献者的提交，或用 amend 改写它。
3. 审查通过后，获授权时可用 `gh pr review <number> --approve` 批准。社区 PR 使用 `gh pr merge <number> --rebase` 合并，保持线性历史并保留各提交的 author。
4. 合并前后用 `git log --format="%an - %s"` 核对归属。由维护者新开 PR 时，在说明中标注原贡献者，并在获授权后回原 PR 告知处理结果。
