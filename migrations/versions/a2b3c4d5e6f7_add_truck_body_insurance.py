"""Add body insurance separately; existing insurance remains personnel insurance.

Revision ID: a2b3c4d5e6f7
Revises: f1a2b3c4d5e6
"""
from alembic import op
import sqlalchemy as sa


revision = 'a2b3c4d5e6f7'
down_revision = 'f1a2b3c4d5e6'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('trucks') as batch:
        batch.add_column(sa.Column(
            'body_insurance_expiry_date', sa.Date(), nullable=True,
            comment='Ngày hết hạn bảo hiểm thân xe',
        ))


def downgrade():
    trucks = sa.table('trucks', sa.column('body_insurance_expiry_date', sa.Date()))
    entered = op.get_bind().execute(sa.select(trucks.c.body_insurance_expiry_date).where(
        trucks.c.body_insurance_expiry_date.isnot(None)).limit(1)).first()
    if entered is not None:
        raise RuntimeError(
            'Cannot downgrade: body insurance dates would be lost. '
            'Back up and explicitly reconcile these dates first.'
        )
    with op.batch_alter_table('trucks') as batch:
        batch.drop_column('body_insurance_expiry_date')
