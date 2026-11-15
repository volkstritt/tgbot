from aiogram import Router

from . import business, common, courses, fallback, materials, notifications, questions


def build_router() -> Router:
    root = Router()
    # Порядок важен: команды и меню — первыми, разбор свободного текста — последним.
    for module in (common, business, materials, courses, questions, notifications, fallback):
        root.include_router(module.router)
    return root
