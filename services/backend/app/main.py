"""FastAPI application entry point."""

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.router import admin_router, api_router, webhook_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers

# ── TRACE 日志级别 ───────────────────────────────────
# Python 标准 logging 没有 TRACE 级别，这里自定义一个（级别 5，低于 DEBUG=10）。
# 用于高频但低重要度的日志（如 SSE chunk 流、轮询状态等），
# 默认 INFO 级别下不会输出，需要排查时将 root logger 设为 TRACE 即可看到。
_TRACE_LEVEL = 5
logging.addLevelName(_TRACE_LEVEL, "TRACE")


def _trace(self, msg, *args, **kwargs):
    if self.isEnabledFor(_TRACE_LEVEL):
        self._log(_TRACE_LEVEL, msg, args, **kwargs)


logging.Logger.trace = _trace

# ── 滚动日志配置 ─────────────────────────────────────
_LOG_DIR = os.path.join(os.path.dirname(__file__), "..", "logs")
os.makedirs(_LOG_DIR, exist_ok=True)

_app_version = settings.APP_VERSION
_log_formatter = logging.Formatter(
    f"%(asctime)s %(levelname)-5s [{_app_version}] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


class _ColorFormatter(logging.Formatter):
    _COLORS = {
        _TRACE_LEVEL: "\033[90m",        # dark grey
        logging.DEBUG: "\033[37m",       # grey
        logging.INFO: "\033[32m",        # green
        logging.WARNING: "\033[33m",     # yellow
        logging.ERROR: "\033[31m",       # red
        logging.CRITICAL: "\033[1;31m",  # bold red
    }
    _RESET = "\033[0m"

    def __init__(self):
        super().__init__(
            f"%(asctime)s %(colored_level)s [{_app_version}] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

    def format(self, record):
        color = self._COLORS.get(record.levelno, "")
        record.colored_level = f"{color}%(levelname)-5s{self._RESET}" % {"levelname": record.levelname}
        return super().format(record)


# 文件日志：10MB 单文件，保留 5 个历史文件（共 ~60MB）
_file_handler = RotatingFileHandler(
    os.path.join(_LOG_DIR, "staffos.log"),
    maxBytes=10 * 1024 * 1024,
    backupCount=5,
    encoding="utf-8",
)
_file_handler.setFormatter(_log_formatter)
_file_handler.setLevel(logging.INFO)

# 控制台日志（带颜色）
_console_handler = logging.StreamHandler()
_console_handler.setFormatter(_ColorFormatter())
_console_handler.setLevel(logging.INFO)

# 应用到 root logger
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_root_logger.addHandler(_file_handler)
_root_logger.addHandler(_console_handler)

logging.getLogger("sqlalchemy.engine").setLevel(
    logging.INFO if settings.LOG_SQL else logging.WARNING
)

# httpx 默认在 INFO 级别记录每次 HTTP 请求，实例健康巡检（每 60s 轮询所有实例
# /healthz）在实例数量多时会产生大量噪音日志。设为 WARNING 只保留连接异常等告警。
logging.getLogger("httpx").setLevel(logging.WARNING)


class _PoolDisconnectFilter(logging.Filter):
    """CancelledError -> single-line WARNING; GC cleanup -> WARNING; real errors untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.startswith("sqlalchemy.pool"):
            return True
        if record.exc_info and record.exc_info[1]:
            if isinstance(record.exc_info[1], asyncio.CancelledError):
                record.levelno = logging.WARNING
                record.levelname = "WARNING"
                record.msg = "Client disconnect interrupted connection cleanup (CancelledError)"
                record.args = None
                record.exc_info = None
                record.exc_text = None
                return True
        msg = record.getMessage()
        if "garbage collector" in msg and record.levelno >= logging.ERROR:
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
            return True
        return True


_pool_filter = _PoolDisconnectFilter()
_console_handler.addFilter(_pool_filter)
_file_handler.addFilter(_pool_filter)

import warnings  # noqa: E402

from sqlalchemy.exc import SAWarning  # noqa: E402

warnings.filterwarnings(
    "ignore",
    message=r".*garbage collector.*non-checked-in connection.*",
    category=SAWarning,
)

for _uv_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
    _uv_logger = logging.getLogger(_uv_name)
    _uv_logger.handlers.clear()
    _uv_logger.propagate = True


class _NoisyEndpointLogFilter(logging.Filter):
    """Suppress high-frequency polling endpoint access logs unless configured or response is an error.

    Covers:
    - /api/v1/health — health-check probes
    - /api/v1/workbench/instances/.../connection-status — workbench chat-readiness polling
    """

    _SUPPRESSED_PATHS = ("/api/v1/health", "/connection-status")

    def filter(self, record: logging.LogRecord) -> bool:
        if settings.LOG_HEALTH_CHECK:
            return True
        msg = record.getMessage()
        if not any(p in msg for p in self._SUPPRESSED_PATHS):
            return True
        try:
            status_code = record.args[-1]
            if isinstance(status_code, int) and status_code >= 400:
                return True
        except (IndexError, TypeError):
            return True
        return False


logging.getLogger("uvicorn.access").addFilter(_NoisyEndpointLogFilter())


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup / shutdown lifecycle."""
    import json
    import logging

    from sqlalchemy import func, select

    from app.core.deps import async_session_factory, engine
    from app.models.cluster import Cluster, ClusterStatus
    from app.services.k8s.client_manager import k8s_manager

    logger = logging.getLogger(__name__)
    logger.info("StaffOS %s starting (Python %s)", settings.APP_VERSION, sys.version.split()[0])

    if not settings.LLM_PROXY_URL:
        logger.fatal("LLM_PROXY_URL 未配置，服务无法启动。LLM Proxy 为必需组件。")
        sys.exit(1)

    # ── 项目根路径加入 sys.path（用于加载 ee/ 下的 hooks 和 middleware）──
    _proj_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if _proj_root not in sys.path:
        sys.path.insert(0, _proj_root)

    # ── Startup ──────────────────────────────────────

    # ── 自动创建开发数据库（仅 DATABASE_NAME_SUFFIX 非空时触发）──
    if settings.DATABASE_NAME_SUFFIX:
        from urllib.parse import urlparse, urlunparse

        import asyncpg

        parsed = urlparse(settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1))
        target_db = parsed.path.lstrip("/")
        admin_url = urlunparse(parsed._replace(path="/postgres"))
        _auto_conn = await asyncpg.connect(admin_url)
        try:
            exists = await _auto_conn.fetchval(
                "SELECT 1 FROM pg_database WHERE datname = $1", target_db
            )
            if not exists:
                await _auto_conn.execute(f'CREATE DATABASE "{target_db}"')
                logger.info("自动创建开发数据库: %s", target_db)
            else:
                logger.info("开发数据库已存在: %s", target_db)
        finally:
            await _auto_conn.close()

        _target_url = urlunparse(parsed._replace(path=f"/{target_db}"))
        _target_conn = await asyncpg.connect(_target_url)
        try:
            await _target_conn.execute(
                "CREATE SCHEMA IF NOT EXISTS staffos AUTHORIZATION current_user"
            )
            await _target_conn.execute(
                f'ALTER DATABASE "{target_db}" SET search_path TO staffos, public'
            )
            await _target_conn.execute("SET search_path TO staffos, public")
            logger.info("开发数据库 schema 已就绪: staffos (search_path = staffos, public)")
        finally:
            await _target_conn.close()

    # ── 自动迁移（Alembic upgrade head，幂等）──
    async def _auto_migrate():
        from alembic.config import Config

        from alembic import command

        def _run():
            root_log = logging.getLogger()
            saved_handlers = root_log.handlers[:]
            saved_level = root_log.level

            backend_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
            cfg = Config(os.path.join(backend_root, "alembic.ini"))
            cfg.set_main_option("script_location", os.path.join(backend_root, "alembic"))
            command.upgrade(cfg, "head")

            # alembic.ini 的 [loggers] 节会通过 fileConfig() 覆盖 root logger，
            # 将级别设为 WARNING 并替换所有 handler，导致后续 INFO 日志全部丢失。
            # 此处恢复应用自身的日志配置。
            root_log.handlers = saved_handlers
            root_log.level = saved_level
            for name in logging.Logger.manager.loggerDict:
                obj = logging.Logger.manager.loggerDict[name]
                if isinstance(obj, logging.Logger) and obj.disabled:
                    obj.disabled = False

        await asyncio.to_thread(_run)

    if os.environ.get("SKIP_AUTO_MIGRATE") == "1":
        logger.info("SKIP_AUTO_MIGRATE=1，跳过自动迁移")
    else:
        try:
            logger.info("正在执行数据库迁移 (alembic upgrade head) ...")
            await _auto_migrate()
            logger.info("数据库迁移完成")
        except Exception:
            logger.exception("数据库迁移失败，应用无法启动")
            raise

    # ── Egress 配置迁移：env vars → system_configs（幂等）──
    from app.models.system_config import SystemConfig
    from app.services import config_service

    egress_seeds = {
        "egress_deny_cidrs": os.environ.get("EGRESS_DENY_CIDRS", "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"),
        "egress_allow_ports": os.environ.get("EGRESS_ALLOW_PORTS", "80,443"),
        "network_policy_ingress_enabled": "true",
        "network_policy_egress_enabled": "true",
        "ingress_allow_cidrs": "",
        # 出口白名单。**默认空 = 沿用黑名单口径**（0.0.0.0/0 上开 allow_ports、
        # 抠掉 deny_cidrs）。填了就切成白名单：只放行列出的网段。
        # 只能按 CIDR 收窄，按不了域名——NetworkPolicy 没有 DNS 维度。
        "egress_allow_cidrs": os.environ.get("EGRESS_ALLOW_CIDRS", ""),
    }
    async with async_session_factory() as db:
        for _eg_key, _eg_value in egress_seeds.items():
            _eg_row = (await db.execute(
                select(SystemConfig).where(SystemConfig.key == _eg_key, SystemConfig.deleted_at.is_(None))
            )).scalar_one_or_none()
            if _eg_row is None:
                await config_service.set_config(_eg_key, _eg_value, db)
                logger.info("网络策略配置种子: %s = %s", _eg_key, _eg_value)

    # ── 种子数据（幂等，每次启动执行）──
    from app.startup.seed import run_seed, seed_default_engine_version, seed_engine_versions
    _seed_credentials = await run_seed(async_session_factory)
    await seed_engine_versions(async_session_factory)
    await seed_default_engine_version(async_session_factory)

    # ── skill_slugs → template_items 迁移（幂等）──
    async with async_session_factory() as db:
        from app.models.instance_template import InstanceTemplate, TemplateItem

        _tpl_result = await db.execute(
            select(InstanceTemplate).where(
                InstanceTemplate.skill_slugs.isnot(None),
                InstanceTemplate.skill_slugs != "",
                InstanceTemplate.skill_slugs != "[]",
                InstanceTemplate.deleted_at.is_(None),
            )
        )
        _templates_to_migrate = _tpl_result.scalars().all()
        _migrated = 0
        for _tpl in _templates_to_migrate:
            _existing = await db.execute(
                select(func.count()).where(
                    TemplateItem.template_id == _tpl.id,
                    TemplateItem.deleted_at.is_(None),
                )
            )
            if (_existing.scalar() or 0) > 0:
                continue
            try:
                _slugs = json.loads(_tpl.skill_slugs)
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(_slugs, list):
                continue
            for _idx, _slug in enumerate(_slugs):
                if isinstance(_slug, str) and _slug:
                    db.add(TemplateItem(
                        template_id=_tpl.id,
                        item_type="skill",
                        item_slug=_slug,
                        sort_order=_idx,
                    ))
            _migrated += 1
        if _migrated:
            await db.commit()
            logger.info("skill_slugs → template_items 迁移完成: %d 个模板", _migrated)

    # ── source_registry 回填（幂等）──
    try:
        async with async_session_factory() as _sr_db:
            from sqlalchemy import update as _sa_update

            from app.models.skill import Skill as _SkillModel

            _sr_count_ext = await _sr_db.execute(
                _sa_update(_SkillModel)
                .where(
                    _SkillModel.source_registry.is_(None),
                    _SkillModel.deleted_at.is_(None),
                    _SkillModel.source.notin_(["manual", "agent"]),
                )
                .values(source_registry="local")
            )
            _sr_count_local = await _sr_db.execute(
                _sa_update(_SkillModel)
                .where(
                    _SkillModel.source_registry.is_(None),
                    _SkillModel.deleted_at.is_(None),
                    _SkillModel.source.in_(["manual", "agent"]),
                )
                .values(source_registry="local")
            )
            _sr_total = (_sr_count_ext.rowcount or 0) + (_sr_count_local.rowcount or 0)
            if _sr_total > 0:
                await _sr_db.commit()
                logger.info("source_registry 回填完成: %d 条记录", _sr_total)
    except Exception as _sr_err:
        logger.warning("source_registry 回填跳过（列可能尚未创建）: %s", _sr_err)

    # ── 种子技能导入（幂等，配置驱动）──
    if settings.SEED_SKILLS:
        try:
            async with async_session_factory() as _seed_db:
                import json as _seed_json
                import pathlib

                from app.models.base import not_deleted as _seed_not_deleted
                from app.models.skill import Skill as _SeedSkill
                from app.startup.builtin_skills import seed_builtin_skills

                # 技能模板与脚本分别从 data 根目录解析。
                _data_dir = pathlib.Path(__file__).parent / "data"
                _seed_dir = _data_dir / "skill_templates" / "skill_pack_templates"

                await seed_builtin_skills(async_session_factory)

                _skill_files = [
                    "mcp_blackboard_tools.json",
                    "mcp_workbench_tasks.json",
                    "mcp_proposals.json",
                    "mcp_skill_discovery.json",
                    "mcp_performance_reader.json",
                    "mcp_shared_files.json",
                    "mcp_knowledge.json",
                    "meta_skill_ai_hc.json",
                    "meta_skill_reorg.json",
                    "meta_skill_culture.json",
                    "meta_skill_self_improve.json",
                    "meta_skill_innovation.json",
                    "meta_skill_akr_decomposer.json",
                    "content_topic_editor.json",
                    "content_writer.json",
                    "content_reviewer.json",
                    "content_distributor.json",
                ]
                _seeded_skills = 0
                _updated_skills = 0
                for _fname in _skill_files:
                    _tpl_path = _seed_dir / _fname
                    if not _tpl_path.exists():
                        continue
                    _tpl = _seed_json.loads(_tpl_path.read_text())
                    _slug = _tpl["slug"]

                    _manifest = _tpl.get("manifest", {})
                    if "scripts" in _manifest and isinstance(_manifest["scripts"], list):
                        _scripts_dict = {}
                        _scripts_dir = _data_dir / "skill_scripts"
                        for _sname in _manifest["scripts"]:
                            _spath = _scripts_dir / _sname
                            if _spath.exists():
                                _scripts_dict[_sname] = _spath.read_text()
                            else:
                                logger.warning("Seed missing script: %s for %s", _sname, _slug)
                        _manifest["scripts"] = _scripts_dict

                    _existing = (await _seed_db.execute(
                        select(_SeedSkill).where(_SeedSkill.slug == _slug, _seed_not_deleted(_SeedSkill))
                    )).scalar_one_or_none()
                    if _existing is None:
                        _seed_db.add(_SeedSkill(
                            name=_tpl["name"],
                            slug=_slug,
                            description=_tpl.get("description"),
                            short_description=_tpl.get("short_description"),
                            category=_tpl.get("category"),
                            tags=_seed_json.dumps(_tpl.get("tags", []), ensure_ascii=False),
                            source="official",
                            version="1.0.0",
                            manifest=_seed_json.dumps(_manifest, ensure_ascii=False),
                            is_published=True,
                            review_status="approved",
                            source_registry="local",
                        ))
                        _seeded_skills += 1
                    else:
                        _new_manifest = _seed_json.dumps(_manifest, ensure_ascii=False)
                        _has_change = False
                        if _existing.manifest != _new_manifest:
                            _existing.manifest = _new_manifest
                            _has_change = True

                        # 同步 tags（含 "builtin" 等部署期识别标签），仅限官方本地技能，避免覆盖用户自定义技能
                        if _existing.source == "official" and _existing.source_registry == "local":
                            _new_tags = _seed_json.dumps(_tpl.get("tags", []), ensure_ascii=False)
                            if _existing.tags != _new_tags:
                                _existing.tags = _new_tags
                                _has_change = True

                        # 特殊逻辑：如果是官方本地技能，且名称/描述还是旧的英文（或为空），则更新为新的中文
                        if _existing.source == "official" and _existing.source_registry == "local":
                            # 简单的判断策略：如果包含中文字符，说明已经被人工改过或已经是中文，不再覆盖
                            # 否则（全是英文或为空），则认为可以安全覆盖为模板中的新文案
                            def _is_mostly_english(s: str | None) -> bool:
                                if not s:
                                    return True
                                import re
                                return not bool(re.search(r"[\u4e00-\u9fa5]", s))

                            if _is_mostly_english(_existing.name) and _existing.name != _tpl["name"]:
                                _existing.name = _tpl["name"]
                                _has_change = True
                            if _is_mostly_english(_existing.description) and _existing.description != _tpl.get("description"):
                                _existing.description = _tpl.get("description")
                                _has_change = True
                            if _is_mostly_english(_existing.short_description) and _existing.short_description != _tpl.get("short_description"):
                                _existing.short_description = _tpl.get("short_description")
                                _has_change = True

                        if _has_change:
                            _updated_skills += 1

                if _seeded_skills or _updated_skills:
                    await _seed_db.commit()
                    logger.info(
                        "种子技能导入完成: %d 新增 + %d 更新 skill",
                        _seeded_skills, _updated_skills,
                    )
                else:
                    logger.info("种子技能检查完成，无需导入或更新（均已是最新）")
        except Exception as _seed_err:
            logger.warning("种子技能导入失败: %s", _seed_err)

    # ── 默认工作技能 seed（在 Skill 种子导入之后执行）──
    from app.startup.seed import seed_default_required_skills
    await seed_default_required_skills(async_session_factory)

    # 预热 K8s 连接池：从 DB 加载所有已连接集群
    async with async_session_factory() as db:
        result = await db.execute(
            select(Cluster).where(
                Cluster.status == ClusterStatus.connected,
                Cluster.deleted_at.is_(None),
            )
        )
        clusters = result.scalars().all()
        for cluster in clusters:
            if not cluster.is_k8s:
                continue
            try:
                from app.services.runtime.registries.compute_registry import require_k8s_client
                await require_k8s_client(cluster)
                logger.info("预热集群连接: %s (%s)", cluster.name, cluster.id)
            except Exception as e:
                logger.warning("预热集群 %s 失败: %s", cluster.name, e)

    # ── 补建缺失的 proxy Ingress（按 proxy_endpoint 配置，不限 CE/EE）──
    from app.startup.proxy_reconcile import reconcile_proxy_ingresses
    await reconcile_proxy_ingresses(async_session_factory)

    # ── 收敛上一个进程遗留的在途 run ────────────────
    # 对话是在 SSE 请求的生成器里驱动的，进程一没那个协程就没了，
    # 隔壁实例后来发的收尾帧再也找不到落点，run 会永远停在 running。
    # 放在开始接请求之前跑，避开和新建 run 撞车。
    from app.startup.run_reconcile import reconcile_stale_runs
    await reconcile_stale_runs(async_session_factory)

    # ── 恢复卡在 deploying 状态的实例 ─────────────────
    # 后端重启（如 --reload）会杀死 asyncio.create_task 部署管道，
    # 实例可能永远卡在 deploying。启动时从 K8s 同步真实状态。
    async with async_session_factory() as db:
        from app.models.instance import Instance, InstanceStatus

        stuck_result = await db.execute(
            select(Instance).where(
                Instance.status.in_(["deploying", "creating"]),
                Instance.deleted_at.is_(None),
                # 客居实例没有自己的 Deployment，按 slug 查只会查空；而它的
                # replicas 是 0，一旦查询意外成功还会被判成 ready 直接置 running
                Instance.host_instance_id.is_(None),
            )
        )
        stuck_instances = stuck_result.scalars().all()
        for inst in stuck_instances:
            try:
                cluster_result = await db.execute(
                    select(Cluster).where(
                        Cluster.id == inst.cluster_id,
                        Cluster.deleted_at.is_(None),
                    )
                )
                cluster = cluster_result.scalar_one_or_none()
                if not cluster or not cluster.is_k8s or not cluster.credentials_encrypted:
                    continue

                from app.services.k8s.k8s_client import K8sClient
                api_client = await k8s_manager.get_or_create(cluster.id, cluster.credentials_encrypted)
                k8s = K8sClient(api_client)

                k8s_name = inst.slug or inst.name
                dep_status = await k8s.get_deployment_status(inst.namespace, k8s_name)
                if dep_status["ready_replicas"] >= inst.replicas:
                    inst.status = InstanceStatus.running
                    inst.available_replicas = dep_status["available_replicas"]
                    logger.info("恢复实例状态: %s → running (ready=%d)", inst.name, dep_status["ready_replicas"])
                else:
                    logger.info(
                        "实例 %s 仍未就绪 (ready=%d/%d)，保持 deploying",
                        inst.name, dep_status["ready_replicas"], inst.replicas,
                    )
            except Exception as e:
                logger.warning("恢复实例 %s 状态失败: %s", inst.name, e)

        if stuck_instances:
            await db.commit()

    # 启动集群健康巡检后台任务
    from app.services.health_checker import HealthChecker

    health_checker = HealthChecker(async_session_factory)
    health_checker.start()

    from app.services.instance_health_checker import InstanceHealthChecker

    instance_health_checker = InstanceHealthChecker(async_session_factory)
    instance_health_checker.start()

    from app.services.summary_job import SummaryJob
    summary_job = SummaryJob(async_session_factory)
    summary_job.start()

    from app.services.schedule_runner import ScheduleRunner
    schedule_runner = ScheduleRunner(async_session_factory)
    schedule_runner.start()

    from app.services.instance_schedule_runner import InstanceScheduleRunner
    instance_schedule_runner = InstanceScheduleRunner(async_session_factory)
    instance_schedule_runner.start()

    # 审计原文的保留期清理。留原文是日志审计能查内容的前提，也是这套数据里
    # 唯一会无限膨胀的部分，两件事必须一起上线。
    from app.services.trace_retention import TraceRetentionRunner
    trace_retention_runner = TraceRetentionRunner(
        async_session_factory, retention_days=settings.TRACE_BODY_RETENTION_DAYS,
    )
    trace_retention_runner.start()

    # ProactiveScheduler 暂停：空闲触发每分钟创建一条记录，过于杂乱
    # from app.services.proactive_scheduler import ProactiveScheduler
    # proactive_scheduler = ProactiveScheduler(async_session_factory)
    # proactive_scheduler.start()

    # ── 启动飞书 WebSocket 长链接 ──
    # Feishu WebSocket startup will be re-implemented via channel_config API.
    feishu_ws_clients: list = []

    if feishu_ws_clients:
        logger.info("已启动 %d 个飞书 WebSocket 长链接", len(feishu_ws_clients))

    # ── 修复卡死实例状态 ──
    async with async_session_factory() as db:
        from app.models.instance import Instance
        ws_agents = await db.execute(
            select(Instance).where(
                Instance.status.in_(["restarting", "learning"]),
                Instance.deleted_at.is_(None),
            )
        )
        instances = ws_agents.scalars().all()
        for inst in instances:
            inst.status = "running"
            logger.info("修复卡死状态: %s %s -> running", inst.name, inst.status)
        if instances:
            await db.commit()

    logger.info("Agent Tunnel 已就绪，等待实例主动连接")

    # ── Runtime Platform v2 Startup ──────────────────
    _pg_notify_service = None
    _heartbeat_task = None
    _pg_notify_channels: list[str] = []
    _queue_consumer_task = None
    try:
        if os.environ.get("OTEL_ENABLED", "").lower() in ("1", "true"):
            from app.services.runtime.telemetry import init_telemetry
            init_telemetry()
            logger.info("Runtime v2: OpenTelemetry 已初始化")


        from app.services.runtime.hooks.builtin import register_builtin_hooks
        register_builtin_hooks()
        logger.info("Runtime v2: 内置生命周期钩子已注册")

        from app.services.runtime.pg_notify import PGNotifyService
        _pg_notify_service = PGNotifyService()

        from app.services.runtime.sse_registry import BACKEND_INSTANCE_ID
        _sse_push_channel = f"sse_push:{BACKEND_INSTANCE_ID}"

        async def _on_sse_push(channel: str, payload: str):
            from app.api.workspaces import _workspace_queues
            try:
                import json as _json
                msg = _json.loads(payload) if payload else {}
                ws_id = msg.get("workspace_id", "")
                event_type = msg.get("event_type", "")
                data = msg.get("data", {})
                if ws_id and event_type:
                    queues = _workspace_queues.get(ws_id, set())
                    for q in queues:
                        try:
                            q.put_nowait({"event": event_type, "data": data})
                        except asyncio.QueueFull:
                            logger.warning("SSE queue full (cross-instance) for workspace %s, dropping %s", ws_id, event_type)
            except Exception as e:
                logger.warning("_on_sse_push handler failed: %s", e)

        _pg_notify_service.subscribe(_sse_push_channel, _on_sse_push)

        from app.services.runtime.messaging.queue_consumer import on_queue_notify as _on_queue_notify
        _pg_notify_service.subscribe("message_enqueued", _on_queue_notify)

        _pg_notify_channels = [_sse_push_channel, "message_enqueued"]
        try:
            await _pg_notify_service.start_with_reconnect(engine, _pg_notify_channels)
            logger.info(
                "Runtime v2: PG LISTEN/NOTIFY 已启动 (channels=%s, backend=%s)",
                _pg_notify_channels, BACKEND_INSTANCE_ID,
            )
        except Exception as e:
            logger.warning("Runtime v2: PG LISTEN/NOTIFY 启动失败（非致命）: %s", e)


        from app.services.runtime.failure_recovery import run_heartbeat_scanner
        _heartbeat_task = asyncio.create_task(run_heartbeat_scanner(async_session_factory))
        logger.info("Runtime v2: SSE 心跳扫描已启动")

        from app.services.runtime.messaging.queue_consumer import start_consumer
        _queue_consumer_task = start_consumer(async_session_factory)
        logger.info("Runtime v2: 队列消费者已启动")

        async with async_session_factory() as _mig_db:
            from app.services.runtime.migration import run_full_migration
            migrated = await run_full_migration(_mig_db)
            if any(v > 0 for v in migrated.values()):
                await _mig_db.commit()
                logger.info("Runtime v2: 数据迁移完成 %s", migrated)
    except Exception as e:
        logger.warning("Runtime v2 启动部分失败（非致命）: %s", e)

    _ce_creds = _seed_credentials.get("ce_admin")
    if _ce_creds:
        _ce_label = "Portal 超管初始账号"
        print(  # noqa: T201 — 初始账号横幅需直接输出到控制台
            "\n"
            "========================================\n"
            f"  {_ce_label}\n"
            f"  账号: {_ce_creds['account']}\n"
            f"  密码: {_ce_creds['password']}\n"
            "  请登录后立即修改密码\n"
            "========================================",
            flush=True,
        )

    # ── Security Pipeline 初始化 ─────────────────────
    from app.api.security_ws import set_pipeline
    from app.services.security.loader import create_plugins
    from app.services.security.pipeline import SecurityPipeline

    _security_pipeline = SecurityPipeline()
    # 插件清单来自 SECURITY_PLUGINS（JSON 数组），默认空 = 一个都不加载 =
    # 现有行为不变。在此之前这里硬编码的是 []，插件代码全都写好了却从来没被
    # 装配过 —— 那种「看起来有、其实没生效」比没有更危险。
    _security_plugin_configs: list[dict] = []
    _security_plugins_raw = settings.SECURITY_PLUGINS.strip()
    if _security_plugins_raw:
        try:
            _security_plugin_configs = json.loads(_security_plugins_raw)
            if not isinstance(_security_plugin_configs, list):
                logger.warning("SECURITY_PLUGINS 不是 JSON 数组，已忽略")
                _security_plugin_configs = []
        except json.JSONDecodeError as _spe:
            logger.warning("SECURITY_PLUGINS JSON 解析失败: %s", _spe)

    _security_plugins = await create_plugins(_security_plugin_configs)
    for _sp in _security_plugins:
        _security_pipeline.add_plugin(_sp)
    set_pipeline(_security_pipeline)
    if _security_pipeline.plugin_count:
        logger.info(
            "Security Pipeline 已初始化 (%d plugins)", _security_pipeline.plugin_count,
        )
    else:
        logger.info(
            "Security Pipeline 已初始化，未加载任何插件："
            "工具审批策略仅作声明，不拦截调用（设置 SECURITY_PLUGINS 以启用）",
        )

    # ── Registry Aggregator 初始化 ────────────────────
    from app.services import registry_aggregator
    from app.services.local_adapter import LocalAdapter
    from app.services.registry_adapter import RegistryAdapter

    _reg_adapters: list[RegistryAdapter] = [
        LocalAdapter(session_factory=async_session_factory),
    ]

    _skill_registries_raw = settings.SKILL_REGISTRIES.strip()
    _external_registry_configs: list[dict] = []
    if _skill_registries_raw:
        try:
            _external_registry_configs = json.loads(_skill_registries_raw)
            if not isinstance(_external_registry_configs, list):
                logger.warning("SKILL_REGISTRIES 不是 JSON 数组，已忽略")
                _external_registry_configs = []
        except json.JSONDecodeError as _jde:
            logger.warning("SKILL_REGISTRIES JSON 解析失败: %s", _jde)

    for _rc in _external_registry_configs:
        _rtype = _rc.get("type", "")
        _rid = _rc.get("id", _rtype)
        _rurl = _rc.get("url", "")
        _rname = _rc.get("name", _rid)
        _rkey = _rc.get("api_key", "")

        if _rtype == "clawhub" and _rurl:
            from app.services.clawhub_adapter import ClawHubAdapter
            _reg_adapters.append(
                ClawHubAdapter(registry_id=_rid, registry_name=_rname, base_url=_rurl, api_key=_rkey)
            )
            logger.info("已注册 ClawHubAdapter (stub): %s (%s)", _rid, _rurl)
        else:
            logger.warning("未知 registry type=%s, id=%s, 已跳过", _rtype, _rid)

    registry_aggregator.init(_reg_adapters)
    logger.info("RegistryAggregator 已初始化 (adapters=%s)", [a.registry_id for a in _reg_adapters])

    async def _run_startup_plugin_sync():
        try:
            from app.services.llm_config_service import startup_plugin_sync
            async with async_session_factory() as db:
                await startup_plugin_sync(db)
        except Exception as e:
            logger.warning("startup_plugin_sync 失败（非致命）: %s", e)

    asyncio.create_task(_run_startup_plugin_sync())

    async def _run_startup_ensure_default_tools():
        try:
            from app.services.llm_config_service import startup_ensure_default_tools
            async with async_session_factory() as db:
                await startup_ensure_default_tools(db)
        except Exception as e:
            logger.warning("startup_ensure_default_tools 失败（非致命）: %s", e)

    asyncio.create_task(_run_startup_ensure_default_tools())

    # 重启恢复：扫描 status=processing 且较老的 KB 文档，重新调度入库 worker
    async def _run_knowledge_ingest_recovery():
        try:
            from app.services.knowledge.ingest_worker import recover_stale_ingests
            await recover_stale_ingests()
        except Exception as e:
            logger.warning("KB ingest recover 失败（非致命）: %s", e)

    asyncio.create_task(_run_knowledge_ingest_recovery())

    # 内置智能体补种：存量部署的初始化标志早已置上，不补一次就永远没有开箱即用的
    # 那批 AI 员工；以后新增模板也靠这条路补发。已下发过的记在 system_config，
    # 用户删掉的不会复活。
    async def _run_builtin_agents_autoheal():
        try:
            from app.services import builtin_agents
            await builtin_agents.autoheal()
        except Exception as e:
            logger.warning("内置智能体补种失败（非致命）: %s", e)

    asyncio.create_task(_run_builtin_agents_autoheal())

    # 调度协作群的自动归档：建群即转正之后没有「保存为群组」这道人工闸，一次性
    # 任务留下的死群会把办公室列表撑爆，靠这条长驻协程按闲置天数收走（不删数据）。
    from app.services.dispatch.group_archive import run_group_archive_scanner
    _group_archive_task = asyncio.create_task(
        run_group_archive_scanner(async_session_factory)
    )

    # ── 匿名安装遥测（CE-only，一次性上报到 PostHog）──
    async def _run_telemetry():
        try:
            async with async_session_factory() as db:
                from app.services import telemetry_service
                await telemetry_service.report_installation_once(db)
        except Exception as e:
            logger.warning("遥测上报失败（非致命）: %s", e)

    # 遥测已跳过（统一版本，不再区分 CE/EE）
    logger.info("遥测已跳过")

    yield

    # ── Security Pipeline 销毁 ────────────────────────
    await _security_pipeline.destroy()
    set_pipeline(None)

    if _group_archive_task and not _group_archive_task.done():
        _group_archive_task.cancel()

    await trace_retention_runner.stop()

    # ── Runtime Platform v2 Shutdown ─────────────────
    try:
        from app.services.runtime.messaging.queue_consumer import stop_consumer
        stop_consumer()

        if _heartbeat_task and not _heartbeat_task.done():
            _heartbeat_task.cancel()
        if _pg_notify_service:
            try:
                await _pg_notify_service.shutdown()
            except Exception:
                logger.warning("Failed to stop PG NOTIFY listeners", exc_info=True)
        try:
            async with async_session_factory() as _shutdown_db:
                from app.services.runtime import sse_registry
                await sse_registry.cleanup_backend_connections(_shutdown_db)
                await _shutdown_db.commit()
        except Exception:
            logger.warning("Failed to cleanup SSE backend connections", exc_info=True)
        from app.services.runtime.failure_recovery import shutdown_cleanup
        await shutdown_cleanup(async_session_factory)
        logger.info("Runtime v2: 已清理")
    except Exception as e:
        logger.warning("Runtime v2 关闭部分失败: %s", e)

    # ── Shutdown ─────────────────────────────────────
    for ws_client in feishu_ws_clients:
        ws_client.stop()
    logger.info("Agent Tunnel 连接将随进程退出自动关闭")
    await summary_job.stop()
    await schedule_runner.stop()
    await instance_schedule_runner.stop()
    # await proactive_scheduler.stop()  # ProactiveScheduler 已暂停启动
    await instance_health_checker.stop()
    await health_checker.stop()
    await k8s_manager.close_all()
    logger.info("已关闭所有 K8s 连接")
    await registry_aggregator.close()
    logger.info("RegistryAggregator 已关闭")
    await engine.dispose()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/docs",
    lifespan=lifespan,
)

# ── CORS ─────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class _NoCacheAPIMiddleware:
    """Pure ASGI middleware — no BaseHTTPMiddleware task-group wrapping."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                ct = headers.get("content-type", "")
                if "text/event-stream" in ct:
                    headers["X-Accel-Buffering"] = "no"
                    headers["Cache-Control"] = "no-cache"
                elif "cache-control" not in headers:
                    headers.append("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, _send)


app.add_middleware(_NoCacheAPIMiddleware)

# ── Exception handlers ───────────────────────────────
register_exception_handlers(app)

# ── Routers ──────────────────────────────────────────
app.include_router(api_router, prefix="/api/v1")
app.include_router(admin_router, prefix="/api/v1/admin")
app.include_router(webhook_router)

# ── Hooks / Middleware 加载 ────────────────────────
try:
    from app.services.audit_handler import register_ce_audit_handler
    register_ce_audit_handler()

    # 成员钩子与 RBAC 角色 provider 随多租户一并移除（app/services/member_hooks.py
    # 与 app/services/rbac/ 已删空），权限判定改由 User.role 直接给出。

    logging.getLogger(__name__).info("Hooks / Middleware 已加载（含操作审计）")
except Exception:
    logging.getLogger(__name__).exception("Hooks / Middleware 加载失败")
    raise

# ── Static files (前端 build 产物) ───────────────────
# 生产环境：Vite build 后的 dist 目录会被复制到 static/
static_dir = os.path.join(os.path.dirname(__file__), "..", "static")
if os.path.isdir(static_dir):
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="frontend")
