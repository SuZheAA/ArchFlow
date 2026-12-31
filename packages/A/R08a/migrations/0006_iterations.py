"""按项目保存不可覆盖的设计决策。"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    op.create_table(
        "iterations",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.project_id"), nullable=False),
        sa.Column("version_id", sa.String(64), nullable=False),
        sa.Column("record", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("project_id", "version_id"),
    )


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT 1 FROM iterations LIMIT 1").first():
        raise RuntimeError("已有设计迭代，请从完整备份恢复")
    op.drop_table("iterations")
