"""add Security attendance shift settings

Revision ID: a7c9e1b3d5f0
Revises: f3a5c7e9b1d2
Create Date: 2026-12-08 12:00:00.000000

One small settings table (a single row, written the first time an
authorised user saves Attendance Settings). No row == the built-in
defaults (Day 05:00, late 08:15; Night 17:30, late 18:30), so existing
installations keep working with no data step and no punch is touched.
"""
from alembic import op
import sqlalchemy as sa


revision = 'a7c9e1b3d5f0'
down_revision = 'f3a5c7e9b1d2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'security_attendance_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('day_start', sa.Time(), nullable=False),
        sa.Column('day_late', sa.Time(), nullable=False),
        sa.Column('night_start', sa.Time(), nullable=False),
        sa.Column('night_late', sa.Time(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('updated_by', sa.String(length=80), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade():
    op.drop_table('security_attendance_settings')
