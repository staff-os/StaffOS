from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = ""
    HTTPS_PROXY: str = ""
    LLM_LOG_CONTENT: bool = False
    # 细粒度日志审计要看到「提示词里到底发了什么」，所以默认留存请求与响应原文。
    # 与 LLM_LOG_CONTENT 分开：那个开关是给排障临时开的、只管请求体、不脱敏也不截断，
    # 两者混用会让「原文为什么在/为什么不在」说不清楚。
    # 关掉它，审计仍能回答调用事实、token、耗时与错误，只是看不到内容。
    LLM_TRACE_BODY: bool = True
    # 单条原文的字符上限，超出截断并标记 body_truncated。
    LLM_TRACE_BODY_MAX_CHARS: int = 32768
    # 平台主体（后端自身推理）的认证 key。与后端的 LLM_PROXY_PLATFORM_KEY 同值。
    # 留空则平台主体认证整体关闭 —— 绝不能让空值放行任何请求。
    PLATFORM_API_KEY: str = ""
    CODEX_COMMAND: str = "codex"
    CODEX_HOME: str = ""
    CODEX_SKIP_GIT_REPO_CHECK: bool = True
    CODEX_BYPASS_APPROVALS_AND_SANDBOX: bool = False
    CODEX_TIMEOUT_SECONDS: int = 300

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
