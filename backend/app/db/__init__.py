"""SQLite 数据层。

模块分工（改代码前先看这里）：

```text
schema.py      表结构 DDL + 迁移清单（唯一写 CREATE TABLE 的地方）
database.py    连接工厂与迁移执行（短连接、WAL、幂等 ensure_ready）
repository.py  数据访问层（唯一写 SELECT / INSERT / UPDATE 的地方）
service.py     Session 领域规则（存在性 / 归属 / 状态），不写 SQL
errors.py      结构化异常（session_not_found / finished / forbidden / storage_error）
deps.py        FastAPI 依赖（学生标识、Repository 装配）
__main__.py    `python -m app.db`：初始化并打印数据库概要
```

**本包故意不在 `__init__` 里做二次导出**：子模块之间互相引用（repository →
schema、deps → repository），集中在 `__init__` 里 re-export 会制造导入顺序陷阱。
一律用显式路径导入，例如：

```python
from app.db.repository import Repository
from app.db.deps import get_repository, get_student_id
```
"""
