"""Add isolated opt-in Android sessions and one latest GPS point per user.

Revision ID: c1d2e3f4a5b6
Revises: b8d2c4f6a091
"""
from alembic import op
import sqlalchemy as sa

revision = 'c1d2e3f4a5b6'
down_revision = 'b8d2c4f6a091'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('mobile_tracking_states',
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('truck_id', sa.Integer(), sa.ForeignKey('trucks.id'), nullable=True),
        sa.Column('token_digest', sa.String(64), unique=True, nullable=True),
        sa.Column('credential_digest', sa.String(64), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('tracking_active', sa.Boolean(), nullable=False),
        sa.Column('latitude', sa.Float(), nullable=True),
        sa.Column('longitude', sa.Float(), nullable=True),
        sa.Column('accuracy', sa.Float(), nullable=True),
        sa.Column('captured_at', sa.DateTime(), nullable=True),
        sa.Column('received_at', sa.DateTime(), nullable=True))


def downgrade():
    # Export GPS data first if needed. No business tables are altered.
    op.drop_table('mobile_tracking_states')
