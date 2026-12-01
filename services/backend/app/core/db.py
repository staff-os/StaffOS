"""数据库引擎与会话工厂。

从 ``deps.py`` 拆出来的原因：``security.py`` 只需要 ``get_db``，却因此要
``from app.core.deps import get_db``，而 ``deps.py`` 又要用 ``security`` 里的
``get_current_user`` 组装 RBAC 依赖 —— 两边互相 import，谁先被加载谁就能起来，
从另一头进去就是 ImportError。把「数据库设施」和「RBAC 依赖」分开后环就断了：
两者都只依赖本模块，本模块谁也不依赖。

``deps.py`` 仍原样 re-export 这三个符号，既有 ``from app.core.deps import ...``
不受影响。
"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

_connect_args: dict = {"ssl": False}
if settings.DATABASE_NAME_SUFFIX:
    _connect_args["server_settings"] = {"search_path": "staffos, public"}

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    connect_args=_connect_args,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_POOL_MAX_OVERFLOW,
)
async_session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield a database session, auto-close on exit."""
    async with async_session_factory() as session:
        yield session
