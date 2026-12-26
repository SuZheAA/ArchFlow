"""记录首次保存决策的本机 UTC 时间。旧版本留空。"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"


def upgrade():
    op.add_column("iterations", sa.Column("recorded_at", sa.Text(), nullable=True))
    op.add_column("iterations", sa.Column("recorded_sha256", sa.String(64), nullable=True))


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT 1 FROM iterations LIMIT 1").first():
        raise RuntimeError("已有设计迭代，请从完整备份恢复")
    op.drop_column("iterations", "recorded_sha256")
    op.drop_column("iterations", "recorded_at")
