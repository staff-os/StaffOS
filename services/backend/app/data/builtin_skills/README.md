# builtin_skills

内置技能采用「一技能一目录」管理：

- `catalog.json`：技能索引，定义 slug、版本、标签、工具白名单等元数据。
- `<slug>/SKILL.md`：技能正文（front matter + 规则说明），智能体的入口文件。
- `<slug>/` 下的其他文件（`scripts/`、`references/`、`assets/`、`templates/` 等）：随技能一起下发到实例。

启动流程：

1. `app.startup.builtin_skills.seed_builtin_skills` 读取 `catalog.json`。
2. 把 `SKILL.md` 正文写入 `skills.manifest.skill.content`，目录名写入 `skills.manifest.skill.source_dir`。
3. 计算目录内容指纹并入 checksum，写入 `manifest._builtin.checksum`。
4. 若数据库中同 slug 技能不存在则创建；存在且 checksum/version 变化则增量升级。

## 文件下发

**技能文件不进数据库。** manifest 里只有一个 `source_dir` 指针，权威副本始终是后端磁盘上的 `builtin_skills/<slug>/`。

安装到实例时，`skill_service._deploy_skill_from_manifest` 见到 `skill.source_dir` 即调用 `adapter.deploy_skill_dir`，把整个目录**原样拷贝**到实例的技能目录 —— 不做任何筛选，`README.md`、`design/`、二进制资源一律照搬，实例上的技能目录与本目录逐字节一致。所以 `SKILL.md` 里可以直接写 `bash scripts/make.sh`、`python3 scripts/xxx.py` 这类相对路径调用。

拷贝由 `RemoteFS.copy_tree` 承担，两种运行时各走各的路径：

- Docker：实例数据在宿主机路径上，直接 `shutil.copytree`
- K8s：打成 tar 一次性投递并解包，避免逐文件 `exec_in_pod`，同时保住可执行位

拷贝前会先清空目标目录，源里删掉的文件不会在实例上残留。

`skill.content` 仍然保留：下游 frontmatter 校验、学习任务下发直接读它，不能省。

外部 registry 同步来的技能没有 `source_dir`，仍走 `skill.files` 的 manifest 下发路径。

## 升级策略

- 改任意 `<slug>/` 下的文件或 `catalog.json`，checksum 自动变化，下次启动即升级对应技能，不需要手动改 version。
- 未变化技能不会重复写库。
- **升级只更新 Skill 表，不会回填已安装该技能的实例**（`install_skill_prerestart` 遇到 `installed` 状态直接返回）。平台超管可调用 `POST /api/workspaces/maintenance/redeploy-builtin-skills` 补发。先用默认的 `dry_run: true` 查看待补清单，可传 `slugs` 或 `instance_ids` 缩小范围。确认后传 `dry_run: false` 下发。
- 外部来源的技能需要按安装来源重新部署实例或经技能安装流程重新下发。

## 运行时依赖

技能脚本依赖的 Python 包、npm 包不能靠运行时安装 —— 内网环境拿不到 PyPI 与 npm registry。依赖统一在工作引擎镜像构建期预装：

- 清单：`artifacts/qwenpaw-image/skill-python-requirements.txt`、`skill-npm-globals.txt`
- 校验：`tests/test_skill_dependencies.py` 扫描技能目录里的 `pip install` / `npm install -g` 声明与清单比对，漏项测试失败
- 详细约束（依赖为何不能装在 `/root/.qwenpaw` 下等）见 `artifacts/qwenpaw-image/README.md`

## 新增技能

在本目录建 `<slug>/` 放好 `SKILL.md` 与附属文件，再往 `catalog.json` 加一项即可。附属文件零配置自动生效，无需在 catalog 里逐个声明。

技能带脚本时，还要把脚本依赖补进上述镜像清单并重建引擎镜像，否则内网环境下技能不可用。

注意 `catalog.json` 的 `scripts` 字段指的是 `app/data/skill_scripts/` 下的**平台侧 API 脚本**（`staffos_blackboard.py` 等），与技能自带的 `scripts/` 目录无关，不要混用。
