"""规格预设的加载。

原本只有 ``api/spec_presets.py`` 一个读点，逻辑就写在那儿。托管环境要按
``compute.spec_key`` 解析出 CPU / 内存，成了第二个读点——下沉到服务层而不是
抄一遍：管理员改过的档位存在 ``system_configs`` 里，两处各读一遍迟早会分叉。
"""

import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.spec_preset import (
    DEFAULT_SPEC_PRESETS,
    SPEC_PRESET_CONFIG_KEY,
    SpecPresetInput,
    SpecPresetOutput,
    derive_preset,
)

logger = logging.getLogger(__name__)


async def load_presets(db: AsyncSession) -> list[SpecPresetInput]:
    """读管理员改过的档位，没有或读不懂就用默认档位。"""
    from app.services import config_service

    raw = await config_service.get_config(SPEC_PRESET_CONFIG_KEY, db)
    if raw is None:
        return [SpecPresetInput(**p) for p in DEFAULT_SPEC_PRESETS]
    try:
        items = json.loads(raw)
        return [SpecPresetInput.model_validate(item) for item in items]
    except Exception:
        logger.warning("规格预设解析失败，回落到默认档位")
        return [SpecPresetInput(**p) for p in DEFAULT_SPEC_PRESETS]


async def resolve_preset(spec_key: str, db: AsyncSession) -> SpecPresetOutput | None:
    """按档位 key 取派生后的规格。key 不存在返回 None，由调用方决定怎么办。"""
    for preset in await load_presets(db):
        if preset.key == spec_key:
            return derive_preset(preset)
    return None
