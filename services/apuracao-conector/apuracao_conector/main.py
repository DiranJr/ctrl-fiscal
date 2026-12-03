"""Entrypoint ASGI: uvicorn apuracao_conector.main:app"""
from ctrl_common.config import env
from ctrl_common.logs import configure_logging

from .app import create_app
from .settings import ConectorSettings

configure_logging(env("LOG_LEVEL", "INFO"))
app = create_app(ConectorSettings.from_env())
