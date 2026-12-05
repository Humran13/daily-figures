"""add persistent spare part units

Revision ID: e2b4c6d8f0a1
Revises: d81f4c2b7a95
Create Date: 2026-12-04 12:00:00.000000

One authoritative, case-insensitively unique unit list for spare parts
(and therefore Stock In / Stock Out). Seeds the original defaults plus every
distinct unit already used by an existing spare part, so no data is lost.
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa


revision = 'e2b4c6d8f0a1'
down_revision = 'd81f4c2b7a95'
branch_labels = None
depends_on = None

DEFAULT_UNITS = ('pcs', 'rolls', 'metres', 'sets', 'litres')


def upgrade():
    table = op.create_table(
        'spare_part_units',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=20), nullable=False),
        sa.Column('name_key', sa.String(length=20), nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('spare_part_units', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_spare_part_units_name_key'), ['name_key'], unique=True)

    bind = op.get_bind()
    used = [r[0] for r in bind.execute(sa.text("SELECT DISTINCT unit FROM spare_parts ORDER BY unit")).fetchall()]
    seen = set()
    rows = []
    for raw in list(DEFAULT_UNITS) + used:
        name = ' '.join(str(raw or '').split())
        key = name.casefold()
        if not name or key == 'other' or key in seen:
            continue
        seen.add(key)
        rows.append({'name': name, 'name_key': key, 'created_at': datetime.utcnow()})
    if rows:
        op.bulk_insert(table, rows)


def downgrade():
    with op.batch_alter_table('spare_part_units', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_spare_part_units_name_key'))
    op.drop_table('spare_part_units')
