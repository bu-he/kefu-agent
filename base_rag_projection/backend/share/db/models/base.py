# share/db/models/base.py —— 所有 ORM 模型的公共父类

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
