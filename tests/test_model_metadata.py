"""模型元数据自检。

历史问题：AIModelConfig.tenant_id 曾同时声明 ``index=True`` 与显式同名
``Index("ix_ai_model_config_tenant_id", ...)``，导致 SQLModel.metadata 中
出现两个同名索引，任何 ``SQLModel.metadata.create_all()`` 都会抛
``index ix_ai_model_config_tenant_id already exists``，
事件等模块的用例因此在 setup 阶段批量 ERROR。

这里做两道保险：索引名在同一张表内唯一 + 从 metadata 建表能一次成功。
"""

from collections import Counter

from sqlalchemy import create_engine
from sqlmodel import SQLModel

# 自研模型显式导入，确保它们进入 metadata 接受自检
import keep.api.models.db.ack_record  # noqa: F401
import keep.api.models.db.ai_model_config  # noqa: F401
import keep.api.models.db.schedule  # noqa: F401


def test_table_index_names_are_unique():
    duplicates = {}
    for table in SQLModel.metadata.tables.values():
        counts = Counter(index.name for index in table.indexes if index.name)
        dup = {name: count for name, count in counts.items() if count > 1}
        if dup:
            duplicates[table.name] = dup

    assert not duplicates, f"表内存在重复索引名，create_all 会失败: {duplicates}"


def test_metadata_create_all_on_sqlite():
    SQLModel.metadata.create_all(create_engine("sqlite://"))

    index_names = {
        index.name
        for index in SQLModel.metadata.tables["ai_model_config"].indexes
    }
    assert "ix_ai_model_config_tenant_id" in index_names
    assert "ix_ai_model_config_tenant_name" in index_names
