from aiogram import Router
from .stickers import router as stickers_router
from .callbacks import router as callbacks_router


def get_main_router() -> Router:
    main_router = Router()
    main_router.include_router(stickers_router)
    main_router.include_router(callbacks_router)  # ← добавили
    return main_router