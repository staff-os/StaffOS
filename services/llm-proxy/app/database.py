from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings

# pool_size=20 + max_overflow=30 = 最多 50 个并发连接。
# 原先 5+10=15 在高并发流式请求下频繁耗尽（_record_usage 在每个请求结束时
# 都要拿连接写用量日志），导致后端平台推理（标题总结等）被波及返回 500。
engine = create_async_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=30,
    pool_timeout=10,
)
async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def get_session():
    async with async_session() as session:
        yield session
