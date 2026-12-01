"""DockerComputeProvider — manages agent instances as Docker Compose services."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.services.docker_constants import DOCKER_DATA_DIR, DOCKER_HOST_DATA_DIR
from app.services.runtime.compute.base import (
    ComputeHandle,
    InstanceComputeConfig,
)

logger = logging.getLogger(__name__)

# 本 provider 生成的 compose 文件里，主服务固定叫这个名（见 _build_compose_yaml）。
# 容器的 com.docker.compose.service 标签等于它 = 这个容器是后端自己建的；不等于
# （比如仓库根 docker-compose.yml 的 shared-host）= 归外部 compose 管，后端不能碰。
BACKEND_COMPOSE_SERVICE = "agent"

_LOCALHOST_RE = re.compile(r"(https?://)(localhost|127\.0\.0\.1)(:\d+)?")
_WINDOWS_HOST_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_ARM_IMAGE_TAG_RE = re.compile(r"-(arm|arm64)(?:[._-]|$)", re.IGNORECASE)


def _docker_endpoint_host() -> str:
    """Return the hostname for reaching host-mapped ports from the backend process.

    Inside a container: host.docker.internal (host ports are not on localhost).
    On the host directly: localhost.
    """
    if os.path.exists("/.dockerenv") or os.environ.get("DOCKER_DATA_DIR"):
        return "host.docker.internal"
    return "localhost"


def _parse_cpu(cpu_str: str) -> float:
    """Convert K8s-style cpu (e.g. '2000m', '2') to Docker cpus float."""
    s = cpu_str.strip().lower()
    if s.endswith("m"):
        return int(s[:-1]) / 1000
    return float(s)


_K8S_MEM_SUFFIXES: dict[str, str] = {
    "ki": "k", "mi": "m", "gi": "g", "ti": "t", "pi": "p",
}


def _parse_mem(mem_str: str) -> str:
    """Convert K8s-style memory (e.g. '2Gi', '512Mi') to Docker format ('2g', '512m')."""
    s = mem_str.strip()
    lower = s.lower()
    for k8s_suffix, docker_suffix in _K8S_MEM_SUFFIXES.items():
        if lower.endswith(k8s_suffix):
            return s[:-len(k8s_suffix)] + docker_suffix
    if lower[-1:].isdigit() or lower.endswith(("k", "m", "g", "t", "b")):
        return s
    raise ValueError(f"Unsupported memory unit: {mem_str!r}")


def _extract_docker_error(stderr_text: str) -> str:
    """Extract the meaningful error from docker compose stderr, stripping progress noise."""
    marker = "Error response from daemon:"
    idx = stderr_text.find(marker)
    if idx != -1:
        return stderr_text[idx:].strip()[:500]
    idx2 = stderr_text.rfind("Error")
    if idx2 != -1:
        return stderr_text[idx2:].strip()[:500]
    return stderr_text.strip()[:500]


def _is_windows_path(path: str) -> bool:
    return bool(_WINDOWS_HOST_PATH_RE.match(path))


def _join_host_path(base: str, *parts: str) -> str:
    if _is_windows_path(base):
        return str(PureWindowsPath(base, *parts))
    return str(PurePosixPath(base, *parts))


def _pure_host_path(path: str) -> PureWindowsPath | PurePosixPath:
    if _is_windows_path(path):
        return PureWindowsPath(path)
    return PurePosixPath(path)


def _compose_path_for_slug(slug: str) -> str:
    return str(DOCKER_DATA_DIR / slug / "docker-compose.yml")


def _remap_legacy_compose_path(stored_path: str) -> str:
    if not stored_path:
        return ""

    try:
        rel = _pure_host_path(stored_path).relative_to(_pure_host_path(DOCKER_HOST_DATA_DIR))
    except ValueError:
        return ""

    return str(DOCKER_DATA_DIR.joinpath(*rel.parts))


def _resolve_compose_path(slug: str, stored_path: str) -> str:
    current_path = _compose_path_for_slug(slug)
    if os.path.exists(current_path):
        return current_path

    remapped_path = _remap_legacy_compose_path(stored_path)
    if remapped_path and os.path.exists(remapped_path):
        return remapped_path

    if stored_path and os.path.exists(stored_path):
        return stored_path

    return current_path


def _resolve_docker_platform(config: InstanceComputeConfig) -> str:
    explicit_platform = str(config.env_vars.get("DOCKER_PLATFORM", "")).strip()
    if explicit_platform:
        return explicit_platform

    image = str(config.env_vars.get("DOCKER_IMAGE", f"staffos:{config.image_version}"))
    image_ref = image.rsplit(":", 1)[-1] if ":" in image else image
    if _ARM_IMAGE_TAG_RE.search(image_ref):
        return "linux/arm64"
    return "linux/amd64"


async def _seed_template_from_image(config: InstanceComputeConfig, data_dir: Path) -> None:
    """从镜像中提取配置模板到宿主机 data 目录（仅首次部署时需要）。

    Docker Compose 部署时，空目录 bind mount 到容器的 data_dir 会遮盖镜像内
    预置的模板文件。此处通过 docker create + cp 从镜像提取模板，确保 entrypoint
    首次启动时能正确生成 openclaw.json。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
    rt_spec = RUNTIME_REGISTRY.get(config.runtime)
    if not rt_spec:
        return

    template_rel = rt_spec.docker_seed_template_rel
    if not template_rel:
        return

    container_data_dir = rt_spec.data_dir_container_path
    host_template = data_dir / template_rel

    # 已存在则跳过（已有实例或已迁移数据）
    if host_template.exists():
        return

    image = config.env_vars.get("DOCKER_IMAGE", f"staffos:{config.image_version}")
    platform = _resolve_docker_platform(config)
    tmp_container = f"tmpl-seed-{config.slug}-{uuid.uuid4().hex[:8]}"

    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "create", "--platform", platform, "--name", tmp_container, image,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            logger.warning("seed_template: docker create failed: %s", stderr.decode().strip()[:300])
            return
        container_id = stdout.decode().strip()
        if not container_id:
            logger.warning("seed_template: docker create returned empty id for %s", config.slug)
            return

        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "cp",
                f"{container_id}:{container_data_dir}/{template_rel}",
                str(host_template),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, cp_stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.warning("seed_template: docker cp failed: %s", cp_stderr.decode().strip()[:300])
                return
            logger.info("seed_template: copied %s from %s to %s", template_rel, image, host_template)
        finally:
            rm_proc = await asyncio.create_subprocess_exec(
                "docker", "rm", container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await rm_proc.wait()
    except Exception:
        logger.warning("seed_template: unexpected error for %s", config.slug, exc_info=True)


async def inspect_container(
    name: str, *, container_port: int | None = None,
) -> dict | None:
    """探查一个**不由本 provider 创建**的容器：是否在跑、用的什么镜像、映射到哪个端口。

    共享宿主静态化之后，宿主容器由仓库根目录的 ``docker-compose.yml`` 起，后端只
    认领它在 ``instances`` 表里的那一行（``builtin_agents.claim_hosts``）。认领之前
    必须确认容器真的在：否则会留下一行指向空气的宿主，那比没有宿主更糟——客居实例
    会正常挂上去，然后每一次对话和文件读写都失败，而列表里看着一切正常。

    返回 ``None`` 表示容器不存在、docker 不可用，或输出无法解析——三种情况调用方
    的处置相同（别认领），不必区分。

    ``compose_service`` 是容器所属的 compose 服务名，用来分辨这个容器是谁起的：
    本 provider 自建的固定叫 :data:`BACKEND_COMPOSE_SERVICE`，别的值（如仓库根
    ``docker-compose.yml`` 里的 ``shared-host``）说明容器归外部 compose 管，后端
    不该去重建或销毁它。
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "inspect", "--format", "{{json .}}", name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return None
    except Exception:
        logger.warning("docker inspect 失败: %s", name, exc_info=True)
        return None

    # 整个对象一次拿回来自己解析，而不是拼一串 --format 字段：label 值和端口
    # 绑定里都可能有空格，按空格切分早晚会切错一次
    try:
        data = json.loads(stdout.decode() or "{}")
    except ValueError:
        logger.warning("docker inspect 输出无法解析: %s", name)
        return None
    if not isinstance(data, dict):
        return None

    state = data.get("State") if isinstance(data.get("State"), dict) else {}
    config = data.get("Config") if isinstance(data.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    net = data.get("NetworkSettings") if isinstance(data.get("NetworkSettings"), dict) else {}
    ports = net.get("Ports") if isinstance(net.get("Ports"), dict) else {}

    # 先按引擎端口精确取，取不到再回落到任意一个映射：多端口容器上
    # 「随便挑一个」会挑错，而宿主的对外地址是要写进实例记录给人看的
    host_port = ""
    candidates = []
    if container_port:
        candidates.append(ports.get(f"{container_port}/tcp"))
    candidates.extend(v for k, v in ports.items() if k != f"{container_port}/tcp")
    for bindings in candidates:
        if isinstance(bindings, list) and bindings:
            host_port = str(bindings[0].get("HostPort") or "")
            if host_port:
                break

    return {
        "running": bool(state.get("Running")),
        "image": str(config.get("Image") or ""),
        "host_port": host_port,
        "compose_service": str(labels.get("com.docker.compose.service") or ""),
    }


def _build_compose_yaml(config: InstanceComputeConfig) -> dict:
    """Generate a docker-compose service definition with full resource config."""
    env = {
        k: _LOCALHOST_RE.sub(r"\1host.docker.internal\3", str(v))
        for k, v in config.env_vars.items()
    }
    host_port = env.get("DOCKER_HOST_PORT", "3000")
    platform = _resolve_docker_platform(config)

    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
    rt_spec = RUNTIME_REGISTRY.get(config.runtime)
    container_data_dir = rt_spec.data_dir_container_path if rt_spec else "/root/.openclaw"
    host_data_dir = _join_host_path(DOCKER_HOST_DATA_DIR, config.slug, "data")

    main_service: dict = {
        "image": env.get("DOCKER_IMAGE", f"staffos:{config.image_version}"),
        "container_name": config.slug,
        "environment": env,
        "ports": [f"{host_port}:{config.gateway_port}"],
        "volumes": [{
            "type": "bind",
            "source": host_data_dir,
            "target": container_data_dir,
        }],
        "restart": "unless-stopped",
        "platform": platform,
        "networks": [f"{config.slug}-net"],
        "extra_hosts": ["host.docker.internal:host-gateway"],
    }

    if rt_spec and rt_spec.docker_command:
        main_service["command"] = list(rt_spec.docker_command)

    # 引擎自带 bubblewrap 沙箱的，放开 Docker 默认 seccomp——该 profile 拦掉
    # clone(CLONE_NEWUSER)，沙箱建不起来就会退化成逐条人工审批。放开后 agent
    # 执行的命令改由 bubblewrap 隔离，比无沙箱直跑更严。
    if rt_spec and rt_spec.needs_userns_sandbox:
        main_service["security_opt"] = ["seccomp=unconfined"]

    if config.mem_limit:
        main_service["mem_limit"] = _parse_mem(config.mem_limit)
    if config.cpu_limit:
        try:
            parsed = _parse_cpu(config.cpu_limit)
            available = os.cpu_count() or 1
            if parsed <= available:
                main_service["cpus"] = parsed
            else:
                logger.warning(
                    "requested cpus %.2f exceeds available %d, skipping cpu limit",
                    parsed, available,
                )
        except (ValueError, TypeError):
            pass

    if config.companion and config.companion.enabled:
        companion = {
            "image": config.companion.image or "staffos-companion:latest",
            "container_name": f"{config.slug}-companion",
            "environment": config.companion.env_vars,
            "ports": [str(config.companion.port)],
            "restart": "unless-stopped",
            "platform": platform,
            "depends_on": ["agent"],
            "networks": [f"{config.slug}-net"],
            "extra_hosts": ["host.docker.internal:host-gateway"],
        }
        return {
            "services": {"agent": main_service, "companion": companion},
            "networks": {f"{config.slug}-net": {"driver": "bridge"}},
        }

    return {
        "services": {"agent": main_service},
        "networks": {f"{config.slug}-net": {"driver": "bridge"}},
    }


class DockerComputeProvider:
    """Docker compose-based compute provider for local/dev agent instances."""

    provider_id = "docker"

    async def create_instance(
        self, config: InstanceComputeConfig, **kwargs,
    ) -> ComputeHandle:
        logger.info("DockerComputeProvider.create_instance: %s (slug=%s)", config.instance_id, config.slug)

        project_dir = str(DOCKER_DATA_DIR / config.slug)
        os.makedirs(project_dir, exist_ok=True)
        data_dir = DOCKER_DATA_DIR / config.slug / "data"
        os.makedirs(str(data_dir), exist_ok=True)

        # 从镜像中提取模板文件到宿主机 data 目录，确保 entrypoint 首次启动能生成配置
        await _seed_template_from_image(config, data_dir)

        compose = _build_compose_yaml(config)
        compose_path = _compose_path_for_slug(config.slug)

        try:
            import yaml
            with open(compose_path, "w") as f:
                yaml.dump(compose, f, default_flow_style=False)
        except ImportError:
            with open(compose_path, "w") as f:
                json.dump(compose, f, indent=2)

        # 先 pull 再 up：同 tag 的镜像内容变了时，本地那份旧的不会自动更新，
        # `up -d` 看不出差异就是个 no-op，容器还是跑着旧镜像。拉到新 digest 之后
        # `up -d` 才会认为配置变了并重建容器。
        #
        # 单独一步而不是 `up -d --pull always`：pull 失败要能给出自己的原因
        # （registry 不通、tag 不存在、没有权限），混在 up 的输出里挑不出来。
        if config.force_pull:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "docker", "compose", "-f", compose_path, "pull",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                if proc.returncode != 0:
                    raw = stderr.decode()
                    logger.error("docker compose pull failed: %s", raw)
                    raise RuntimeError(f"拉取镜像失败: {_extract_docker_error(raw)}")
            except FileNotFoundError:
                raise RuntimeError("docker compose 未安装")

        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "compose", "-f", compose_path, "up", "-d",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                raw = stderr.decode()
                logger.error("docker compose up failed: %s", raw)
                raise RuntimeError(f"docker compose up 失败: {_extract_docker_error(raw)}")
        except FileNotFoundError:
            raise RuntimeError("docker compose 未安装")

        host_port = config.env_vars.get("DOCKER_HOST_PORT", "3000")
        host = _docker_endpoint_host()
        return ComputeHandle(
            provider=self.provider_id,
            instance_id=config.instance_id,
            namespace=config.namespace,
            endpoint=f"http://{host}:{host_port}",
            status="running",
            extra={"compose_path": compose_path, "slug": config.slug, "runtime": config.runtime},
        )

    async def destroy_instance(self, handle: ComputeHandle, **kwargs) -> None:
        logger.info("DockerComputeProvider.destroy_instance: %s", handle.instance_id)
        slug = handle.extra.get("slug", handle.instance_id)
        compose_path = _resolve_compose_path(slug, handle.extra.get("compose_path", ""))
        if compose_path and os.path.exists(compose_path):
            try:
                proc = await asyncio.create_subprocess_exec(
                    "docker", "compose", "-f", compose_path, "down", "-v",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                if proc.returncode == 0:
                    return
                logger.warning("docker compose down failed: %s", stderr.decode().strip()[:300])
            except Exception as e:
                logger.warning("docker compose down failed: %s", e)

        for container_name in (f"{slug}-companion", slug):
            try:
                proc = await asyncio.create_subprocess_exec(
                    "docker", "rm", "-f", container_name,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                if proc.returncode != 0 and "No such container" not in stderr.decode():
                    logger.warning("docker rm failed for %s: %s", container_name, stderr.decode().strip()[:300])
            except Exception as e:
                logger.warning("docker rm failed for %s: %s", container_name, e)

        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "network", "rm", f"{slug}-net",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0 and "No such network" not in stderr.decode():
                logger.warning("docker network rm failed for %s-net: %s", slug, stderr.decode().strip()[:300])
        except Exception as e:
            logger.warning("docker network rm failed for %s-net: %s", slug, e)

    async def get_status(self, handle: ComputeHandle) -> str:
        slug = handle.extra.get("slug", handle.instance_id)
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "inspect", "--format", "{{.State.Status}}", slug,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                status = stdout.decode().strip()
                status_map = {"running": "running", "exited": "stopped", "paused": "stopped"}
                return status_map.get(status, status)
        except Exception:
            logger.warning("docker inspect failed for slug=%s", slug, exc_info=True)
        return "unknown"

    async def get_endpoint(self, handle: ComputeHandle) -> str:
        return handle.endpoint

    async def get_logs(self, handle: ComputeHandle, *, tail: int = 50) -> str:
        slug = handle.extra.get("slug", handle.instance_id)
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "logs", "--tail", str(tail), slug,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await proc.communicate()
            return stdout.decode() if stdout else ""
        except Exception:
            return ""

    async def update_instance(
        self, handle: ComputeHandle, config: InstanceComputeConfig,
    ) -> ComputeHandle:
        logger.info("DockerComputeProvider.update_instance: %s", handle.instance_id)
        await self.destroy_instance(handle)
        return await self.create_instance(config)

    async def restart_instance(self, handle: ComputeHandle) -> None:
        slug = handle.extra.get("slug", handle.instance_id)
        compose_path = _resolve_compose_path(slug, handle.extra.get("compose_path", ""))
        if compose_path and os.path.exists(compose_path):
            proc = await asyncio.create_subprocess_exec(
                "docker", "compose", "-f", compose_path, "restart",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"docker compose restart 失败: {_extract_docker_error(stderr.decode())}")
        else:
            proc = await asyncio.create_subprocess_exec(
                "docker", "restart", slug,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"docker restart 失败: {_extract_docker_error(stderr.decode())}")

    async def scale_instance(self, handle: ComputeHandle, replicas: int) -> ComputeHandle:
        slug = handle.extra.get("slug", handle.instance_id)
        compose_path = _resolve_compose_path(slug, handle.extra.get("compose_path", ""))
        if compose_path and os.path.exists(compose_path):
            proc = await asyncio.create_subprocess_exec(
                "docker", "compose", "-f", compose_path, "up", "-d",
                "--scale", f"agent={replicas}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"docker compose scale 失败: {_extract_docker_error(stderr.decode())}")
        handle.extra["replicas"] = replicas
        return handle

    async def health_check(self, handle: ComputeHandle) -> dict:
        try:
            status = await self.get_status(handle)
        except Exception as e:
            return {"healthy": False, "detail": f"docker inspect failed: {e}"}
        if status != "running":
            return {"healthy": False, "detail": f"container {status}"}

        runtime = (handle.extra or {}).get("runtime", "openclaw")
        from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
        rt_spec = RUNTIME_REGISTRY.get(runtime)
        probe_path = rt_spec.health_probe_path if rt_spec else "/"

        if probe_path is None:
            return {"healthy": True, "detail": "container running (no http probe)"}

        from app.services.runtime.compute.base import http_probe
        endpoint = handle.endpoint
        if endpoint:
            host = _docker_endpoint_host()
            if host != "localhost":
                endpoint = endpoint.replace("localhost", host).replace("127.0.0.1", host)
        return await http_probe(endpoint, path=probe_path)
