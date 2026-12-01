"""Portal instance file management endpoints — read & write (instance admin only)."""

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.security import get_current_user
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services import enterprise_file_service, instance_member_service

logger = logging.getLogger(__name__)

router = APIRouter()


class WriteFileRequest(BaseModel):
    path: str
    content: str


class CreateFolderRequest(BaseModel):
    path: str


@router.get("/{instance_id}/files", response_model=ApiResponse)
async def list_files(
    instance_id: str,
    path: str = Query(default="", alias="path"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    data = await enterprise_file_service.list_files_for_instance(instance_id, path, db)
    return ApiResponse(data=data)


@router.get("/{instance_id}/files/content", response_model=ApiResponse)
async def read_file_content(
    instance_id: str,
    path: str = Query(..., alias="path"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    data = await enterprise_file_service.read_file_for_instance(instance_id, path, db)
    return ApiResponse(data=data)


@router.put("/{instance_id}/files/content", response_model=ApiResponse)
async def write_file_content(
    instance_id: str,
    body: WriteFileRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    data = await enterprise_file_service.write_file_content(
        instance_id, body.path, body.content, db
    )
    return ApiResponse(data=data)


@router.get("/{instance_id}/files/download")
async def download_file(
    instance_id: str,
    path: str = Query(..., alias="path"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    raw_bytes, filename, mime_type = await enterprise_file_service.download_file_for_instance(
        instance_id, path, db
    )
    filename_encoded = quote(filename, safe="")
    return Response(
        content=raw_bytes,
        media_type=mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename_encoded}",
            "Content-Length": str(len(raw_bytes)),
        },
    )


@router.post("/{instance_id}/files/upload", response_model=ApiResponse)
async def upload_files(
    instance_id: str,
    files: list[UploadFile] = File(...),
    target_path: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload one or more files to instance. Supports folder upload via webkitRelativePath."""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )

    if len(files) == 1 and not getattr(files[0], "webkitRelativePath", ""):
        # Single file upload
        content = await files[0].read()
        filename = files[0].filename or "unnamed"
        target = f"{target_path}/{filename}" if target_path else filename
        result = await enterprise_file_service.upload_file_to_instance(
            instance_id, target, content, db
        )
        return ApiResponse(data=result)
    else:
        # Multiple files or folder upload
        file_list = []
        for upload_file in files:
            content = await upload_file.read()
            # Use webkitRelativePath for folder structure, fallback to filename
            rel_path = getattr(upload_file, "webkitRelativePath", "") or upload_file.filename or "unnamed"
            file_list.append((rel_path, content))

        result = await enterprise_file_service.upload_folder_to_instance(
            instance_id, target_path, file_list, db
        )
        return ApiResponse(data=result)


@router.post("/{instance_id}/files/folder", response_model=ApiResponse)
async def create_folder(
    instance_id: str,
    body: CreateFolderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new folder in instance."""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    result = await enterprise_file_service.create_folder_in_instance(
        instance_id, body.path, db
    )
    return ApiResponse(data=result)


@router.delete("/{instance_id}/files", response_model=ApiResponse)
async def delete_file_or_folder(
    instance_id: str,
    path: str = Query(..., alias="path"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete a file or folder from instance."""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    result = await enterprise_file_service.delete_file_or_folder_in_instance(
        instance_id, path, db
    )
    return ApiResponse(data=result)
