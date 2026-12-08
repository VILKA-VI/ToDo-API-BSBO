from typing import List

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_async_session
from dependencies import get_current_admin
from models import User, Task

router = APIRouter(prefix="/admin", tags=["admin"])


class UserWithTasksCount(BaseModel):
    id: int
    nickname: str
    email: str
    role: str
    tasks_count: int


@router.get("/users", response_model=List[UserWithTasksCount])
async def get_all_users(
    db: AsyncSession = Depends(get_async_session),
    admin: User = Depends(get_current_admin),  # только для ADMIN (иначе 403)
):
    result = await db.execute(
        select(User, func.count(Task.id))
        .outerjoin(Task, Task.user_id == User.id)
        .group_by(User.id)
        .order_by(User.id)
    )
    return [
        UserWithTasksCount(
            id=u.id, nickname=u.nickname, email=u.email,
            role=u.role.value, tasks_count=count,
        )
        for u, count in result.all()
    ]