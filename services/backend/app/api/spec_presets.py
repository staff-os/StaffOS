"""Spec presets read API: return instance spec presets with derived resource values."""

import logging

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.spec_preset import SpecPresetOutput, derive_preset
from app.services import spec_preset_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("", response_model=ApiResponse[list[SpecPresetOutput]])
async def get_spec_presets(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    presets = await spec_preset_service.load_presets(db)
    return ApiResponse(data=[derive_preset(p) for p in presets])
