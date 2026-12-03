"""个人反馈经验。"""

from alembic import op

from tara_agent.persistence.models import FeedbackExperience

revision = "20261116_08"
down_revision = "20260922_07"
branch_labels = None
depends_on = None


def upgrade():
    FeedbackExperience.__table__.create(op.get_bind())


def downgrade():
    FeedbackExperience.__table__.drop(op.get_bind())
