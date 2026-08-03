from .base import Base
from .bootstrap import initialize_application_data
from .database import engine, register_models
from .schema import ensure_database_schema


def init_database() -> None:
    register_models()
    ensure_database_schema(engine, Base.metadata)
    initialize_application_data()
