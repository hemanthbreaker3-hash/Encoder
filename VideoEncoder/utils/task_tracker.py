import time
from typing import Any, Dict, Optional

_ACTIVE_TASK: Optional[Dict[str, Any]] = None


def start_task(
    user_id: int,
    chat_id: int,
    filename: str = "Processing...",
    stage: str = "Initializing",
    mode: str = "encode",
    quality: str = "Source",
    pass_info: Optional[str] = None,
) -> None:
    global _ACTIVE_TASK
    now = time.time()
    _ACTIVE_TASK = {
        "user_id": int(user_id) if user_id is not None else 0,
        "chat_id": int(chat_id) if chat_id is not None else 0,
        "filename": filename or "Processing...",
        "stage": stage,
        "mode": mode,
        "quality": quality,
        "pass_info": pass_info,
        "percent": 0.0,
        "speed": "—",
        "processed": "—",
        "total": "—",
        "elapsed": "0s",
        "eta": "Calculating...",
        "started_at": now,
        "updated_at": now,
    }


def update_task(**kwargs: Any) -> None:
    global _ACTIVE_TASK
    if _ACTIVE_TASK is None:
        return
    for k, v in kwargs.items():
        if v is not None:
            _ACTIVE_TASK[k] = v
    _ACTIVE_TASK["updated_at"] = time.time()


def get_active_task() -> Optional[Dict[str, Any]]:
    if _ACTIVE_TASK is None:
        return None
    return dict(_ACTIVE_TASK)


def clear_task() -> None:
    global _ACTIVE_TASK
    _ACTIVE_TASK = None
