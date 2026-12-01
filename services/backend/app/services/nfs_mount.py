"""Remote file operations on OpenClaw Pods via kubectl exec.

Replaces the previous NFS mount approach. Each file read/write/delete
is a single exec call to the target Pod — no temp dirs, no bulk sync.

``copy_tree`` is the one exception: pushing a whole directory file-by-file
would cost one exec per file, so PodFS ships a tar archive instead. DockerFS
resolves to a host path and copies directly.
"""

import base64
import io
import json
import logging
import pathlib
import shutil
import tarfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.services.k8s.client_manager import k8s_manager
from app.services.k8s.k8s_client import K8sClient

logger = logging.getLogger(__name__)

CHUNK_SIZE = 98_000

# scan_skills 的带内标记：数据根目录不存在或为空。走明文（不是 base64 的 JSON），
# 调用方据此抛 SkillScanError 而不是把空列表当成真实结果。
_DATA_ROOT_UNUSABLE = "__DATA_ROOT_UNUSABLE__"


def _umask_prefix(mode: int | None) -> str:
    """写敏感文件时的 ``umask`` 前缀，让文件一创建就是目标权限。

    先写后 chmod 会留一个短暂的 0644 窗口。窗口再短也没必要留——密钥文件在
    容器里和引擎进程同处一个文件系统。
    """
    return "" if mode is None else f"umask {0o777 - mode:03o} && "


class NFSMountError(AppException):
    def __init__(self, message: str = "远程文件操作失败", message_key: str | None = None):
        super().__init__(code=50300, message=message, status_code=503, message_key=message_key)


class SkillScanError(Exception):
    """scan_skills 执行失败（区别于"Pod 内没有 skill"的正常空结果）。

    不继承 AppException，由调用方捕获后走降级路径，不应被 API 全局异常处理器拦截。
    """


class PodFS:
    """Remote filesystem proxy — each method is one kubectl exec call."""

    def __init__(
        self, k8s: K8sClient, ns: str, pod: str, container: str,
        home_prefix: str = ".openclaw",
    ):
        self._k8s = k8s
        self._ns = ns
        self._pod = pod
        self._container = container
        # 引擎数据根（相对 /root/），scan_skills 用它区分「没有技能」与「数据目录不可用」
        self._home_prefix = home_prefix.strip("/")

    async def read_text(self, path: str) -> str | None:
        """Read a file from the Pod. Returns None if the file does not exist."""
        try:
            result = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c", f"cat '/root/{path}' 2>/dev/null || true"],
                container=self._container,
            )
            return result if result else None
        except Exception:
            return None

    async def read_binary(self, path: str) -> bytes | None:
        """Read a file as raw bytes via base64 encoding (exec channel cannot transmit raw binary)."""
        try:
            result = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c", f"base64 '/root/{path}' 2>/dev/null"],
                container=self._container,
            )
            if not result:
                return None
            return base64.b64decode(result)
        except Exception:
            return None

    async def write_text(
        self, path: str, content: str, *, mode: int | None = None,
    ) -> None:
        """Write content to a file in the Pod (creates parent dirs).

        *mode* 用于密钥文件（``RuntimeSpec.secret_files``）：``umask`` 让新建的
        文件一出生就是那个权限，``chmod`` 兜住文件已经存在的情况——umask 只管
        创建，重写一个 0644 的旧文件不会把它收紧。
        """
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        if len(encoded) < CHUNK_SIZE:
            await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c",
                 f"{_umask_prefix(mode)}mkdir -p \"$(dirname '/root/{path}')\" && "
                 f"printf '%s' '{encoded}' | base64 -d > '/root/{path}'"],
                container=self._container,
            )
        else:
            await self._chunked_write(path, encoded, mode=mode)
        if mode is not None:
            await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["chmod", f"{mode:o}", f"/root/{path}"],
                container=self._container,
            )

    async def _chunked_write(
        self, path: str, encoded: str, *, mode: int | None = None,
    ) -> None:
        tmp = "/tmp/_ndk_upload.b64"
        await self._k8s.exec_in_pod(
            self._ns, self._pod, ["rm", "-f", tmp],
            container=self._container,
        )
        for i in range(0, len(encoded), CHUNK_SIZE):
            chunk = encoded[i:i + CHUNK_SIZE]
            await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c", f"printf '%s' '{chunk}' >> {tmp}"],
                container=self._container,
            )
        await self._k8s.exec_in_pod(
            self._ns, self._pod,
            ["bash", "-c",
             f"{_umask_prefix(mode)}mkdir -p \"$(dirname '/root/{path}')\" && "
             f"base64 -d {tmp} > '/root/{path}' && rm -f {tmp}"],
            container=self._container,
        )

    async def remove(self, path: str) -> None:
        """Remove a file or directory from the Pod."""
        await self._k8s.exec_in_pod(
            self._ns, self._pod,
            ["rm", "-rf", f"/root/{path}"],
            container=self._container,
        )

    async def exists(self, path: str) -> bool:
        try:
            await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["test", "-e", f"/root/{path}"],
                container=self._container,
            )
            return True
        except Exception:
            return False

    async def mkdir(self, path: str) -> None:
        await self._k8s.exec_in_pod(
            self._ns, self._pod,
            ["mkdir", "-p", f"/root/{path}"],
            container=self._container,
        )

    async def write_binary(self, path: str, content: bytes) -> None:
        """Write binary content to a file in the Pod (creates parent dirs)."""
        encoded = base64.b64encode(content).decode("ascii")
        if len(encoded) < CHUNK_SIZE:
            await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c",
                 f"mkdir -p \"$(dirname '/root/{path}')\" && "
                 f"printf '%s' '{encoded}' | base64 -d > '/root/{path}'"],
                container=self._container,
            )
        else:
            await self._chunked_write(path, encoded)

    async def copy_tree(self, local_src: pathlib.Path, remote_dest: str) -> int:
        """Replace ``remote_dest`` with the full contents of ``local_src``.

        Ships one tar archive instead of one exec per file — a 74-file skill
        would otherwise cost 74 round trips. tar also preserves the executable
        bit, which per-file base64 writes lose.
        """
        buf = io.BytesIO()
        count = 0
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for entry in sorted(local_src.rglob("*")):
                tar.add(entry, arcname=entry.relative_to(local_src).as_posix())
                if entry.is_file():
                    count += 1

        # write_binary always prefixes /root/, so keep the temp archive there
        # too and reference the same absolute path in the extract command.
        tmp_rel = f"_ndk_tree_{abs(hash(remote_dest)) % (2**32):x}.tgz"
        tmp_abs = f"/root/{tmp_rel}"
        # write_binary chunks anything over CHUNK_SIZE, so large skills are fine.
        await self.write_binary(tmp_rel, buf.getvalue())
        await self._k8s.exec_in_pod(
            self._ns, self._pod,
            ["bash", "-c",
             f"rm -rf '/root/{remote_dest}' && mkdir -p '/root/{remote_dest}' && "
             f"tar xzf '{tmp_abs}' -C '/root/{remote_dest}' && rm -f '{tmp_abs}'"],
            container=self._container,
        )
        return count

    async def append_text(self, path: str, content: str) -> None:
        """Append content to a file in the Pod."""
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        await self._k8s.exec_in_pod(
            self._ns, self._pod,
            ["bash", "-c",
             f"printf '%s' '{encoded}' | base64 -d >> '/root/{path}'"],
            container=self._container,
        )

    async def read_last_line(self, path: str) -> str | None:
        """Read the last line of a file from the Pod."""
        try:
            result = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c", f"tail -1 '/root/{path}' 2>/dev/null || true"],
                container=self._container,
            )
            return result if result else None
        except Exception:
            return None

    async def exec_command(self, cmd: list[str]) -> str:
        """Run a command inside the Pod via kubectl exec.

        Mirrors ``DockerFS.exec_command`` so session/DB cleanup helpers work
        uniformly on both backends. ``exec_in_pod`` merges stderr into stdout
        and does not surface the exit code, so callers must treat this as
        best-effort and parse stdout themselves.
        """
        return await self._k8s.exec_in_pod(
            self._ns, self._pod, cmd, container=self._container,
        )

    async def list_dir(self, path: str) -> list[dict] | None:
        """List directory contents with metadata via a single exec call.

        Returns a list of dicts ``{name, is_dir, size, modified_at}`` (may be
        empty for an existing but empty directory) or *None* when the path
        does not exist.
        """
        try:
            result = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c",
                 f"if [ -d '/root/{path}' ]; then "
                 f"find '/root/{path}' -maxdepth 1 -mindepth 1 "
                 f"-printf '%y\\t%s\\t%T@\\t%f\\n' 2>/dev/null; "
                 f"echo '__DIR_OK__'; "
                 f"else echo '__NOT_FOUND__'; fi"],
                container=self._container,
            )
        except Exception:
            return None

        if not result or "__NOT_FOUND__" in result:
            return None

        items: list[dict] = []
        for line in result.strip().splitlines():
            if line == "__DIR_OK__":
                continue
            parts = line.split("\t", 3)
            if len(parts) < 4:
                continue
            ftype, size_str, mtime_str, name = parts
            items.append({
                "name": name,
                "is_dir": ftype == "d",
                "size": int(size_str) if size_str.isdigit() else 0,
                "modified_at": float(mtime_str) if mtime_str.replace(".", "", 1).isdigit() else 0.0,
            })
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return items

    async def file_stat(self, path: str) -> dict | None:
        """Get file metadata: size, modified_at, mime_type."""
        try:
            result = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c",
                 f"if stat -c '%s|%Y' '/root/{path}' 2>/dev/null; then "
                 f"file -bi '/root/{path}' 2>/dev/null || echo 'application/octet-stream'; "
                 f"else echo '__NOT_FOUND__'; fi"],
                container=self._container,
            )
        except Exception:
            return None

        if not result or "__NOT_FOUND__" in result:
            return None

        lines = result.strip().splitlines()
        if len(lines) < 1:
            return None
        stat_parts = lines[0].split("|")
        if len(stat_parts) < 2:
            return None
        mime = lines[1].strip().split(";")[0] if len(lines) > 1 else "application/octet-stream"
        return {
            "size": int(stat_parts[0]) if stat_parts[0].isdigit() else 0,
            "modified_at": float(stat_parts[1]) if stat_parts[1].isdigit() else 0.0,
            "mime_type": mime,
        }


    async def scan_skills(self, skills_dir_rel: str) -> list[dict]:
        """Batch-scan all skill directories under *skills_dir_rel*.

        Uses a single ``bash -c`` exec with a base64-encoded Node.js script
        to list every sub-directory, read its ``SKILL.md`` content, and count
        the files it contains.  The script outputs base64-encoded JSON to
        avoid UTF-8 multi-byte splitting in the WebSocket transport layer.

        Returns ``[{name, content, file_count}]``.
        Raises ``SkillScanError`` on failure (never returns ``[]`` as a
        silent fallback — the caller must distinguish "empty" from "failed").

        数据根目录不存在或整个是空的时，同样抛 ``SkillScanError``：引擎跑起来过就
        一定在数据目录里写过配置，空的只可能是挂载错位或实例从未启动，这时候把空
        结果当成「技能真的没了」会让调用方去软删 InstanceSkill 记录。
        """
        abs_dir = f"/root/{skills_dir_rel}"
        abs_root = f"/root/{self._home_prefix}"
        js = (
            'const fs=require("fs"),path=require("path");'
            f'const root="{abs_root}";'
            'if(!fs.existsSync(root)||fs.readdirSync(root).length===0){'
            f'process.stdout.write("{_DATA_ROOT_UNUSABLE}");}}else{{'
            f'const dir="{abs_dir}";'
            'const r=[];'
            'if(fs.existsSync(dir)){'
            'for(const n of fs.readdirSync(dir).sort()){'
            'const d=path.join(dir,n);'
            'if(!fs.statSync(d).isDirectory())continue;'
            'const md=path.join(d,"SKILL.md");'
            'let c="";'
            'if(fs.existsSync(md))c=fs.readFileSync(md,"utf8");'
            'const fc=fs.readdirSync(d).filter(f=>fs.statSync(path.join(d,f)).isFile()).length;'
            'r.push({name:n,content:c,file_count:fc});'
            '}}'
            'process.stdout.write(Buffer.from(JSON.stringify(r)).toString("base64"));'
            '}'
        )
        encoded = base64.b64encode(js.encode()).decode("ascii")
        try:
            raw = await self._k8s.exec_in_pod(
                self._ns, self._pod,
                ["bash", "-c", f"printf '%s' '{encoded}' | base64 -d | node"],
                container=self._container,
            )
            if not raw:
                return []
            if raw.strip() == _DATA_ROOT_UNUSABLE:
                raise SkillScanError(
                    f"数据目录 /root/{self._home_prefix} 不存在或为空（pod={self._pod}）"
                )
            decoded = base64.b64decode(raw).decode("utf-8")
            return json.loads(decoded)
        except SkillScanError:
            raise
        except Exception as exc:
            logger.warning("scan_skills failed for %s/%s", self._ns, self._pod, exc_info=True)
            raise SkillScanError(f"scan_skills failed: {exc}") from exc


async def _get_k8s_client(instance: Instance, db: AsyncSession) -> K8sClient:
    cluster_result = await db.execute(
        select(Cluster).where(
            Cluster.id == instance.cluster_id,
            Cluster.deleted_at.is_(None),
        )
    )
    cluster = cluster_result.scalar_one_or_none()
    if not cluster or not cluster.is_k8s or not cluster.credentials_encrypted:
        raise NFSMountError("实例所属集群不可用")
    api_client = await k8s_manager.get_or_create(cluster.id, cluster.credentials_encrypted)
    return K8sClient(api_client)


def _k8s_name(instance: Instance) -> str:
    return instance.slug or instance.name


async def _find_running_pod(
    k8s: K8sClient, instance: Instance,
) -> tuple[str, str]:
    """Return (pod_name, container_name) for the first pod with a running container.

    For kubectl exec file operations we only need the container process to be
    alive (state == "running").  The readiness probe is irrelevant here — it
    controls Service routing, not exec availability.
    """
    container = _k8s_name(instance)
    label_selector = f"app.kubernetes.io/name={container}"
    pods = await k8s.list_pods(instance.namespace, label_selector)
    running = [p for p in pods if p["phase"] == "Running"]
    if not running:
        raise NFSMountError("实例无运行中的 Pod，无法同步文件")
    usable = [
        p for p in running
        if any(c.get("state") == "running" for c in p.get("containers", []))
    ]
    if not usable:
        raise NFSMountError(
            "实例正在启动中，请稍后重试",
            message_key="errors.instance.pod_not_ready",
        )
    return usable[0]["name"], container


class DockerFS:
    """Host filesystem proxy for Docker instances — files at DOCKER_DATA_DIR/{slug}/data/."""

    def __init__(self, slug: str, home_prefix: str = ".openclaw"):
        from app.services.docker_constants import DOCKER_DATA_DIR
        self._slug = slug
        self._base = DOCKER_DATA_DIR / slug / "data"
        self._home_prefix = home_prefix.strip("/")
        self._abs_prefix = f"/root/{self._home_prefix}"
        # 这里刻意不建目录。数据目录该由部署流程（compute provider 的 create_instance）
        # 建好并 bind 进容器；在这儿 makedirs 只会在宿主机路径配错时凭空造出一个空目录，
        # 把「实例数据挂到别处去了」掩盖成「这个实例真的没有技能」——线上就是这么丢的。
        if not self._base.exists():
            logger.warning(
                "DockerFS: 实例 %s 的数据目录 %s 不存在。若实例已在运行，"
                "多半是 DOCKER_HOST_DATA_DIR 与容器 bind mount 指向了不同路径",
                slug, self._base,
            )

    @property
    def slug(self) -> str:
        """承载这些文件的实例标识 —— 客居实例解析过来时，这里是**宿主**的 slug。

        它同时是容器名（``exec_command`` 用）和宿主机数据目录名。对外暴露是为了让
        ``qwenpaw_agent_api`` 能判断该走直连 HTTP 还是 ``docker exec``：那个判断依据
        的正是「请求最终落到哪个宿主上」。``PodFS`` 没有这个属性，于是永远走 exec。
        """
        return self._slug

    def host_path(self, remote_path: str) -> pathlib.Path:
        """容器内路径对应的宿主机真实路径。

        Docker 实例的数据目录是 bind mount 的，本进程直接看得见——需要「在文件上跑一个
        本地程序」（比如用 sqlite3 改 history.db）时，走这里比 ``docker exec`` 进容器跑
        一遍强：同一个 inode、同一套文件锁，语义完全一样，但不需要知道容器名。
        ``PodFS`` 没有这个属性，那边只能 exec。
        """
        return self._resolve(remote_path)

    def _resolve(self, remote_path: str) -> pathlib.Path:
        abs_slash = self._abs_prefix + "/"
        if remote_path.startswith(abs_slash):
            rel = remote_path[len(abs_slash):]
        elif remote_path.startswith(self._abs_prefix):
            rel = remote_path[len(self._abs_prefix):]
        elif remote_path.startswith(self._home_prefix + "/"):
            rel = remote_path[len(self._home_prefix) + 1:]
        elif remote_path == self._home_prefix:
            rel = ""
        else:
            rel = remote_path.lstrip("/")
        return self._base / rel

    async def read_text(self, remote_path: str) -> str | None:
        """Read a file from local Docker data dir. Returns None if file does not exist."""
        p = self._resolve(remote_path)
        if not p.exists():
            return None
        return p.read_text(encoding="utf-8")

    async def write_text(
        self, remote_path: str, content: str, *, mode: int | None = None,
    ) -> None:
        """Write a file into the Docker instance's host data dir.

        *mode* 用于密钥文件（``RuntimeSpec.secret_files``）：``os.open`` 带权限
        创建，文件一出生就是那个权限；已经存在的旧文件靠随后的 ``chmod`` 收紧
        （创建时的 mode 对已存在的文件不起作用）。
        """
        p = self._resolve(remote_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if mode is None:
            p.write_text(content, encoding="utf-8")
            return
        import os
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with open(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(str(p), mode)

    async def read_binary(self, remote_path: str) -> bytes | None:
        """Read a file as raw bytes. Returns None if file does not exist."""
        p = self._resolve(remote_path)
        if not p.exists():
            return None
        return p.read_bytes()

    async def write_binary(self, remote_path: str, data: bytes) -> None:
        p = self._resolve(remote_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    async def copy_tree(self, local_src: pathlib.Path, remote_dest: str) -> int:
        """Replace ``remote_dest`` with the full contents of ``local_src``.

        Docker instance data lives on a host path this process can write to
        directly, so this is a plain recursive copy — every file lands byte
        for byte, permissions included.
        """
        dst = self._resolve(remote_dest)
        if dst.exists():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(local_src, dst)
        return sum(1 for p in dst.rglob("*") if p.is_file())

    async def remove(self, remote_path: str) -> None:
        p = self._resolve(remote_path)
        if p.exists():
            if p.is_dir():
                import shutil
                shutil.rmtree(p)
            else:
                p.unlink()

    async def exists(self, remote_path: str) -> bool:
        return self._resolve(remote_path).exists()

    async def mkdir(self, remote_path: str) -> None:
        p = self._resolve(remote_path)
        p.mkdir(parents=True, exist_ok=True)

    async def list_dir(self, remote_path: str) -> list[dict] | None:
        p = self._resolve(remote_path)
        if not p.exists():
            return None
        items = []
        for f in p.iterdir():
            st = f.stat()
            items.append({
                "name": f.name,
                "is_dir": f.is_dir(),
                "size": st.st_size,
                "modified_at": st.st_mtime,
            })
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return items

    async def scan_skills(self, skills_dir_rel: str) -> list[dict]:
        """Scan skills directory — returns [{name, content, file_count}].

        数据根目录不存在或整个是空的时抛 ``SkillScanError``，语义与 :class:`PodFS`
        一致：那说明宿主机数据目录与容器 bind mount 对不上（或实例从未启动），
        不是「这个实例没有技能」。返回空列表会让调用方去软删 InstanceSkill 记录。
        """
        if not self._base.exists() or not any(self._base.iterdir()):
            raise SkillScanError(
                f"数据目录 {self._base} 不存在或为空（实例 {self._slug}）。"
                "检查 DOCKER_HOST_DATA_DIR 与该实例容器的 bind mount 是否指向同一路径"
            )
        skills_dir = self._resolve(skills_dir_rel)
        if not skills_dir.exists():
            return []
        results = []
        for skill_path in sorted(skills_dir.iterdir()):
            if not skill_path.is_dir():
                continue
            skill_md = skill_path / "SKILL.md"
            content = skill_md.read_text(encoding="utf-8") if skill_md.exists() else ""
            file_count = sum(1 for f in skill_path.iterdir() if f.is_file())
            results.append({"name": skill_path.name, "content": content, "file_count": file_count})
        return results

    async def file_stat(self, path: str) -> dict | None:
        import mimetypes
        p = self._resolve(path)
        if not p.exists():
            return None
        st = p.stat()
        mime, _ = mimetypes.guess_type(p.name)
        return {
            "size": st.st_size,
            "modified_at": st.st_mtime,
            "mime_type": mime or "application/octet-stream",
        }

    async def append_text(self, remote_path: str, content: str) -> None:
        p = self._resolve(remote_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(content)

    async def read_last_line(self, remote_path: str) -> str | None:
        p = self._resolve(remote_path)
        if not p.exists():
            return None
        lines = p.read_text(encoding="utf-8").strip().splitlines()
        return lines[-1] if lines else None

    async def exec_command(self, cmd: list[str]) -> str:
        """Run a command inside the Docker container via docker exec."""
        import asyncio
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", self._slug, *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            raise NFSMountError(f"docker exec 失败 (rc={proc.returncode}): {stdout.decode()[:500]}")
        return stdout.decode() if stdout else ""


RemoteFS = PodFS | DockerFS


def _home_prefix_for_runtime(runtime: str) -> str:
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
    spec = RUNTIME_REGISTRY.get(runtime)
    if spec:
        return spec.data_dir_container_path.removeprefix("/root/").strip("/")
    return ".openclaw"


@asynccontextmanager
async def remote_fs(instance: Instance, db: AsyncSession) -> AsyncIterator[RemoteFS]:
    """Yield a filesystem proxy connected to the instance.

    Docker instances use DockerFS (direct host path access).
    K8s instances use PodFS (kubectl exec).

    共享宿主里的客居实例没有自己的容器，这里解析到宿主容器；文件落在哪个
    agent 工作区由调用方传进来的路径决定（``agent_workspace_rel_for`` 等已按
    ``agent_key`` 渲染），两层配合才既连得上容器又不串到邻居的目录里。
    """
    from app.services.instance_carrier import resolve_carrier

    carrier = await resolve_carrier(instance, db)
    if carrier.compute_provider == "docker":
        prefix = _home_prefix_for_runtime(carrier.runtime)
        yield DockerFS(carrier.slug, home_prefix=prefix)
    else:
        k8s = await _get_k8s_client(carrier, db)
        pod_name, container = await _find_running_pod(k8s, carrier)
        logger.debug("remote_fs: pod=%s container=%s ns=%s", pod_name, container, carrier.namespace)
        yield PodFS(
            k8s, carrier.namespace, pod_name, container,
            home_prefix=_home_prefix_for_runtime(carrier.runtime),
        )
