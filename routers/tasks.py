from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, HTTPException, Query, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_async_session
from models import Task

from utils import calculate_quadrant, to_utc

from dependencies import get_current_user
from models import Task, User
from schemas import TaskCreate, TaskUpdate, TaskResponse
from utils import to_utc, calculate_days_left, is_urgent, calculate_quadrant

router = APIRouter(
    prefix="/tasks",
    tags=["tasks"],
    responses={404: {"description": "Task not found"}},
)
def is_admin(user: User) -> bool:
    return user.role.value == "admin"


def to_response(task: Task) -> TaskResponse:
    """ORM-объект -> TaskResponse + days_until_deadline."""
    data = {c.name: getattr(task, c.name) for c in task.__table__.columns}
    data["days_until_deadline"] = (
        calculate_days_left(task.deadline_at) if task.deadline_at else None
    )
    return TaskResponse(**data)


async def get_task_or_error(
    task_id: int, db: AsyncSession, current_user: User
) -> Task:
    """Ищет задачу и проверяет права: 404 если нет, 403 если чужая."""
    result = await db.execute(select(Task).where(Task.id == task_id))
    task = result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    if not is_admin(current_user) and task.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Нет доступа к этой задаче",
        )
    return task


@router.get("", response_model=List[TaskResponse])
async def get_all_tasks(
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_user),
) -> List[TaskResponse]:
    query = select(Task)
    if not is_admin(current_user):
        query = query.where(Task.user_id == current_user.id)
    result = await db.execute(query)
    return [to_response(t) for t in result.scalars().all()]


@router.get("/quadrant/{quadrant}", response_model=List[TaskResponse])
async def get_tasks_by_quadrant(
        quadrant: str,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> List[TaskResponse]:
    if quadrant not in ["Q1", "Q2", "Q3", "Q4"]:
        raise HTTPException(
            status_code=400,
            detail="Неверный квадрант. Используйте: Q1, Q2, Q3, Q4"
        )

        # SELECT * FROM tasks WHERE quadrant = 'Q1'
    query = select(Task).where(Task.quadrant == quadrant)
    if not is_admin(current_user):
        query = query.where(Task.user_id == current_user.id)
    result = await db.execute(query)
    return [to_response(t) for t in result.scalars().all()]



@router.get("/search", response_model=List[TaskResponse])
async def search_tasks(
        q: str = Query(..., min_length=2),
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> List[TaskResponse]:
    keyword = f"%{q.lower()}%"
    query = select(Task).where(
        (Task.title.ilike(keyword)) | (Task.description.ilike(keyword)))
    if not is_admin(current_user):
        query = query.where(Task.user_id == current_user.id)
    result = await db.execute(query)
    tasks = result.scalars().all()
    if not tasks:
        raise HTTPException(status_code=404, detail="По данному запросу ничего не найдено")
    return [to_response(t) for t in tasks]

@router.get("/status/{status_value}", response_model=List[TaskResponse])
async def get_tasks_by_status(
    status_value: str,
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_user),
) -> List[TaskResponse]:
    if status_value not in ["completed", "pending"]:
        raise HTTPException(
            status_code=400,
            detail="Недопустимый статус. Используйте: completed или pending",
        )
    query = select(Task).where(Task.completed == (status_value == "completed"))
    if not is_admin(current_user):
        query = query.where(Task.user_id == current_user.id)
    result = await db.execute(query)
    return [to_response(t) for t in result.scalars().all()]


@router.get("/today", response_model=List[TaskResponse])
async def get_tasks_due_today(
    db: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_user),
) -> List[TaskResponse]:
    """Невыполненные задачи, дедлайн которых сегодня (по UTC, как в utils)."""
    query = select(Task).where(Task.completed == False)  # noqa: E712
    if not is_admin(current_user):
        query = query.where(Task.user_id == current_user.id)
    result = await db.execute(query)
    # фильтруем той же функцией, что и везде -> одинаковая логика "сегодня"
    tasks = [t for t in result.scalars().all() if calculate_days_left(t.deadline_at) == 0]
    return [to_response(t) for t in tasks]
@router.get("/{task_id}", response_model=TaskResponse)
async def get_task_by_id(
        task_id: int,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> TaskResponse:
    # SELECT * FROM tasks WHERE id = task_id
    task = await get_task_or_error(task_id, db, current_user)

    response = to_response(task)
    days = response.days_until_deadline
    if days is not None and days < 0:
        response.status_message = "Задача просрочена"
    else:
        response.status_message = "Все идет по плану!"
    return response
@router.post("/", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
async def create_task(
        task: TaskCreate,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> TaskResponse:
    deadline = to_utc(task.deadline_at)
    # Срочность вычисляется из дедлайна, квадрант определяется автоматически
    urgent = is_urgent(deadline)
    new_task = Task(
        title=task.title,
        description=task.description,
        is_important=task.is_important,
        is_urgent=urgent,
        quadrant=calculate_quadrant(task.is_important, deadline),
        deadline_at=deadline,
        completed=False,
        user_id=current_user.id,  # привязка к текущему пользователю
    )
    db.add(new_task)
    await db.commit()
    await db.refresh(new_task)
    return to_response(new_task)

@router.put("/{task_id}", response_model=TaskResponse)
async def update_task(
        task_id: int,
        task_update: TaskUpdate,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> TaskResponse:
    task = await get_task_or_error(task_id, db, current_user)
    update_data = task_update.model_dump(exclude_unset=True)
    # deadline_at в БД NOT NULL, поэтому явный null не принимаем
    if "deadline_at" in update_data:
        if update_data["deadline_at"] is None:
            raise HTTPException(status_code=400, detail="deadline_at не может быть null")
        update_data["deadline_at"] = to_utc(update_data["deadline_at"])
    for field, value in update_data.items():
        setattr(task, field, value)

        # Пересчитываем квадрант, если изменились важность или дедлайн
        if "is_important" in update_data or "deadline_at" in update_data:
            task.is_urgent = is_urgent(task.deadline_at)
            task.quadrant = calculate_quadrant(task.is_important, task.deadline_at)

    await db.commit()
    await db.refresh(task)
    return to_response(task)

@router.delete("/{task_id}", status_code=status.HTTP_200_OK)
async def delete_task(
        task_id: int,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> dict:
    task = await get_task_or_error(task_id, db, current_user)
    info = {"id": task.id, "title": task.title}
    await db.delete(task)
    await db.commit()
    return {"message": "Задача успешно удалена", **info}

@router.patch("/{task_id}/complete", response_model=TaskResponse)
async def complete_task(
        task_id: int,
        db: AsyncSession = Depends(get_async_session),
        current_user: User = Depends(get_current_user),
) -> TaskResponse:
    task = await get_task_or_error(task_id, db, current_user)
    task.completed = True
    task.completed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(task)

    return to_response(task)