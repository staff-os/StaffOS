"""ClawHub Registry adapter — SkillHub ClawHub 兼容层实现.

对接 SkillHub 暴露的 ClawHub CLI 兼容 API（前缀 ``/api/v1``）：

- ``GET /search?q=&page=&limit=``      搜索（q 必填，page 从 0 开始，无 total）
- ``GET /skills?page=&limit=&sort=``   列表（浏览市场）
- ``GET /skills/{slug}``               详情
- ``GET /resolve?slug=&version=``      解析版本
- ``GET /download?slug=&version=``     302 重定向到对象存储的技能包（tar）

与 SkillHub 协议的差异：响应是裸 DTO（无 ``{code,data}`` 包裹）；字段名是
``displayName``/``summary``；没有 manifest 端点，安装包需 ``download`` 下 tar 后
自行组装成 staffos 的 manifest dict（``{"skill": {"name", "files"}}``）。
"""

from __future__ import annotations

import io
import logging
import tarfile
import zipfile
from datetime import datetime, timezone
from typing import Any

import httpx

from app.services.registry_adapter import (
    RegistryAdapter,
    RegistrySearchResult,
    RegistrySkillDetail,
    RegistrySkillItem,
)

logger = logging.getLogger(__name__)


def _ms_to_dt(value: Any) -> datetime | None:
    """epoch 毫秒 → UTC datetime。"""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _normalize_tags(raw: Any) -> list[str]:
    """SkillHub 的 tags 是 Object，归一成 list[str]。"""
    if isinstance(raw, list):
        return [str(t) for t in raw if t]
    if isinstance(raw, dict):
        # 可能是 {"items": [...]} 或 {tag: weight} 形态
        items = raw.get("items")
        if isinstance(items, list):
            return [str(t) for t in items if t]
        return [str(k) for k in raw.keys()]
    return []


def _stat_int(stats: Any, *keys: str) -> int:
    if isinstance(stats, dict):
        for k in keys:
            v = stats.get(k)
            if isinstance(v, (int, float)):
                return int(v)
    return 0


def _stat_float(stats: Any, *keys: str) -> float:
    if isinstance(stats, dict):
        for k in keys:
            v = stats.get(k)
            if isinstance(v, (int, float)):
                return float(v)
    return 0.0


def _is_text_member(member: tarfile.TarInfo) -> bool:
    return member.isfile()


class ClawHubAdapter(RegistryAdapter):
    """Adapter for SkillHub's ClawHub-compatible ``/api/v1`` endpoints."""

    _TIMEOUT = 8.0

    def __init__(
        self,
        *,
        registry_id: str = "clawhub",
        registry_name: str = "ClawHub",
        base_url: str = "https://clawhub.ai",
        api_key: str = "",
    ) -> None:
        super().__init__(
            registry_id=registry_id,
            registry_name=registry_name,
            base_url=base_url,
        )
        self._api_key = api_key
        headers: dict[str, str] = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.AsyncClient(timeout=self._TIMEOUT, headers=headers)

    # ── helpers ──

    def _url(self, path: str) -> str:
        assert self.base_url is not None
        return f"{self.base_url.rstrip('/')}{path}"

    def _log_error(self, method: str, path: str, exc: Exception) -> None:
        if isinstance(exc, httpx.TimeoutException):
            logger.warning("%s timeout: %s %s", self.registry_name, method, path)
        elif isinstance(exc, httpx.HTTPStatusError):
            logger.warning(
                "%s HTTP %d: %s %s",
                self.registry_name, exc.response.status_code, method, path,
            )
        elif isinstance(exc, httpx.RequestError):
            logger.warning(
                "%s connection error: %s %s -> %s",
                self.registry_name, method, path, exc,
            )
        else:
            logger.warning(
                "%s unexpected error: %s %s -> %s",
                self.registry_name, method, path, exc,
            )

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any | None:
        """GET 裸 JSON（无 code/data 包裹）。失败返回 None。"""
        try:
            resp = await self._http.get(self._url(path), params=params)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            self._log_error("GET", path, e)
            return None

    def _item_from_search_result(self, r: dict[str, Any]) -> RegistrySkillItem:
        return RegistrySkillItem(
            slug=r.get("slug", ""),
            name=r.get("displayName") or r.get("slug", ""),
            description=r.get("summary"),
            short_description=r.get("summary"),
            version=r.get("version"),
            updated_at=_ms_to_dt(r.get("updatedAt")),
            review_status="approved",
            source_registry=self.registry_id,
            source_registry_name=self.registry_name,
        )

    def _item_from_list_item(self, it: dict[str, Any]) -> RegistrySkillItem:
        latest = it.get("latestVersion") or {}
        stats = it.get("stats")
        return RegistrySkillItem(
            slug=it.get("slug", ""),
            name=it.get("displayName") or it.get("slug", ""),
            description=it.get("summary"),
            short_description=it.get("summary"),
            version=latest.get("version") if isinstance(latest, dict) else None,
            tags=_normalize_tags(it.get("tags")),
            install_count=_stat_int(stats, "installs", "installCount", "downloads"),
            avg_rating=_stat_float(stats, "rating", "avgRating"),
            created_at=_ms_to_dt(it.get("createdAt")),
            updated_at=_ms_to_dt(it.get("updatedAt")),
            review_status="approved",
            source_registry=self.registry_id,
            source_registry_name=self.registry_name,
        )

    # ── RegistryAdapter interface ──

    async def search_skills(
        self,
        *,
        keyword: str | None = None,
        tag: str | None = None,
        category: str | None = None,
        source: str | None = None,
        visibility: str | None = None,
        sort: str = "popularity",
        page: int = 1,
        page_size: int = 20,
    ) -> RegistrySearchResult | None:
        # ClawHub 的 page 从 0 开始；staffos 传入 1-based。
        ch_page = max(page - 1, 0)

        if keyword:
            # /search 要求 q 必填
            body = await self._get_json(
                "/api/v1/search",
                {"q": keyword, "page": ch_page, "limit": page_size},
            )
            if body is None:
                return None
            results = body.get("results", []) if isinstance(body, dict) else []
            items = [self._item_from_search_result(r) for r in results]
            return RegistrySearchResult(items=items, total=len(items))

        # 浏览市场 → /skills 列表
        params: dict[str, Any] = {"page": ch_page, "limit": page_size}
        if sort:
            params["sort"] = sort
        body = await self._get_json("/api/v1/skills", params)
        if body is None:
            return None
        raw_items = body.get("items", []) if isinstance(body, dict) else []
        items = [self._item_from_list_item(it) for it in raw_items]
        # 兼容层用游标分页、无精确 total；有 nextCursor 说明还有下一页，
        # 给出一个 >= 当前已知数量的估算值以驱动前端继续翻页。
        has_next = bool(isinstance(body, dict) and body.get("nextCursor"))
        total = page * page_size if has_next else (page - 1) * page_size + len(items)
        return RegistrySearchResult(items=items, total=total)

    async def get_skill(self, slug: str) -> RegistrySkillDetail | None:
        body = await self._get_json(f"/api/v1/skills/{slug}")
        if not isinstance(body, dict):
            return None
        skill = body.get("skill") or {}
        latest = body.get("latestVersion") or {}
        moderation = body.get("moderation") or {}
        # 评分/安装量统计在不同部署里可能挂在 skill.stats 或顶层 stats 下，两处都兜底。
        stats = skill.get("stats") or body.get("stats")
        verdict = moderation.get("verdict") if isinstance(moderation, dict) else None
        # 描述优先取详情专属的长描述（description/readme），缺失时回退 summary。
        description = (
            skill.get("description")
            or skill.get("readme")
            or skill.get("summary")
        )
        version = latest.get("version") if isinstance(latest, dict) else None
        item = RegistrySkillItem(
            slug=skill.get("slug", slug),
            name=skill.get("displayName") or skill.get("slug", slug),
            description=description,
            short_description=skill.get("summary") or description,
            version=version,
            tags=_normalize_tags(skill.get("tags")),
            install_count=_stat_int(stats, "installs", "installCount", "downloads"),
            avg_rating=_stat_float(stats, "rating", "avgRating", "ratingAvg"),
            created_at=_ms_to_dt(skill.get("createdAt")),
            updated_at=_ms_to_dt(skill.get("updatedAt")),
            review_status=verdict or "approved",
            source_registry=self.registry_id,
            source_registry_name=self.registry_name,
        )
        # 注意：SkillHub 详情接口不内嵌 manifest（不同于 SkillHub），技能内容/文件需
        # 额外下载技能包组装。get_skill 保持轻量（仅一次 JSON 请求），不在此处下载
        # 技能包——否则版本检测（check_instance_skill_updates 对每个已安装技能调
        # get_skill）会被迫为每个技能下载整包，既浪费又易超时。manifest 由真正需要
        # 它的调用方（详情页 get_skill、落库 hydrate）按需经 get_manifest 单独补拉。
        return RegistrySkillDetail(**item.model_dump())

    async def get_manifest(self, slug: str, version: str | None = None) -> dict | None:
        """resolve 定版本 → download 下技能包 → 组装 staffos manifest dict。"""
        resolved_version = version or "latest"
        resolve_body = await self._get_json(
            "/api/v1/resolve", {"slug": slug, "version": resolved_version}
        )
        if isinstance(resolve_body, dict):
            match = resolve_body.get("match") or resolve_body.get("latestVersion") or {}
            if isinstance(match, dict) and match.get("version"):
                resolved_version = match["version"]

        # download 返回 302 → 对象存储；跟随重定向取技能包字节流
        try:
            resp = await self._http.get(
                self._url("/api/v1/download"),
                params={"slug": slug, "version": resolved_version},
                follow_redirects=True,
            )
            resp.raise_for_status()
            data = resp.content
        except Exception as e:
            self._log_error("GET", "/api/v1/download", e)
            return None

        files = self._archive_to_files(data)
        if not files:
            logger.warning(
                "%s: 技能包为空或解析失败 slug=%s version=%s",
                self.registry_name, slug, resolved_version,
            )
            return None
        return {"skill": {"name": slug, "files": files}}

    @staticmethod
    def _normalize_files(raw_files: list[tuple[str, str]]) -> list[dict[str, str]]:
        """归一化技能包内文件路径为 [{path, content}]。

        技能包可能是「顶层带一层包裹目录」（如 ``agentguard/SKILL.md``）也可能
        「文件直接在根」（如 ``SKILL.md``、``scripts/run.py``）。仅当所有文件共享同一
        顶层目录时才剥离该目录，否则原样保留相对路径，避免把 ``scripts/run.py``
        误压平成 ``run.py`` 丢失子目录结构。
        """
        cleaned: list[tuple[str, str]] = []
        for name, content in raw_files:
            # 归一化前导 "./" 前缀再去掉前导斜杠；注意不能用 lstrip("./")，
            # 那会把 .clawignore 这类 dotfile 的前导点也吃掉。
            norm = name
            while norm.startswith("./"):
                norm = norm[2:]
            norm = norm.lstrip("/")
            if norm:
                cleaned.append((norm, content))
        if not cleaned:
            return []

        # 计算共同顶层目录：所有路径都含 "/" 且第一段一致时才视为包裹目录
        first_segments = {name.split("/", 1)[0] for name, _ in cleaned}
        has_common_prefix = (
            len(first_segments) == 1
            and all("/" in name for name, _ in cleaned)
        )

        files: list[dict[str, str]] = []
        for name, content in cleaned:
            path = name.split("/", 1)[1] if has_common_prefix else name
            files.append({"path": path, "content": content})
        return files

    @classmethod
    def _archive_to_files(cls, data: bytes) -> list[dict[str, str]]:
        """解析技能包字节流为 [{path, content}]，按 magic bytes 自动识别 ZIP/tar。

        SkillHub download 端点返回 ZIP（``PK\\x03\\x04``），但部分 ClawHub 兼容实现
        可能返回 tar(.gz)，两种格式都支持；二进制成员（无法 UTF-8 解码）跳过。
        """
        if data[:2] == b"PK":
            return cls._zip_to_files(data)
        return cls._tar_to_files(data)

    @classmethod
    def _zip_to_files(cls, data: bytes) -> list[dict[str, str]]:
        raw_files: list[tuple[str, str]] = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    raw = zf.read(info)
                    try:
                        content = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        logger.warning("跳过二进制技能文件: %s", info.filename)
                        continue
                    raw_files.append((info.filename, content))
        except (zipfile.BadZipFile, OSError) as e:
            logger.warning("技能包 zip 解析失败: %s", e)
            return []
        return cls._normalize_files(raw_files)

    @classmethod
    def _tar_to_files(cls, data: bytes) -> list[dict[str, str]]:
        raw_files: list[tuple[str, str]] = []
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                for member in tf.getmembers():
                    if not _is_text_member(member):
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    raw = extracted.read()
                    try:
                        content = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        logger.warning("跳过二进制技能文件: %s", member.name)
                        continue
                    raw_files.append((member.name, content))
        except (tarfile.TarError, EOFError, OSError) as e:
            logger.warning("技能包 tar 解析失败: %s", e)
            return []
        return cls._normalize_files(raw_files)

    async def get_featured(self, limit: int = 10) -> list[RegistrySkillItem] | None:
        body = await self._get_json("/api/v1/skills", {"page": 0, "limit": limit, "sort": "popular"})
        if not isinstance(body, dict):
            return None
        raw_items = body.get("items", [])
        return [self._item_from_list_item(it) for it in raw_items]

    async def get_tags(self) -> list[dict] | None:
        # ClawHub 兼容层无 tags 端点
        return None

    async def get_synergies(self, slug: str) -> list[dict] | None:
        # ClawHub 兼容层无 synergies 端点
        return None

    async def publish_skill(self, manifest: dict) -> dict | None:
        # 发布需 multipart 上传，本期范围为只读 + 安装，暂不实现
        return None

    async def report_install(self, slug: str) -> bool:
        # ClawHub 兼容层无安装计数上报端点
        return False

    async def report_effectiveness(
        self, slug: str, metric_type: str, value: float
    ) -> bool:
        return False

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()
