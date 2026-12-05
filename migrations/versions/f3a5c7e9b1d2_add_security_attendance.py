"""add Security section and biometric attendance tables

Revision ID: f3a5c7e9b1d2
Revises: e2b4c6d8f0a1
Create Date: 2026-12-05 12:00:00.000000

Adds the Security department/section (no user is granted access here;
Super Administrators already have global access, everyone else is granted
Security explicitly) and the three attendance tables. No biometric
template data is stored anywhere.
"""
from alembic import op
import sqlalchemy as sa


revision = 'f3a5c7e9b1d2'
down_revision = 'e2b4c6d8f0a1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'security_attendance_employees',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('device_user_id', sa.String(length=24), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('name_source', sa.String(length=10), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('security_attendance_employees', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_security_attendance_employees_device_user_id'),
                              ['device_user_id'], unique=True)

    op.create_table(
        'security_attendance_imports',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('uploaded_by_user_id', sa.Integer(), nullable=True),
        sa.Column('uploaded_by', sa.String(length=80), nullable=True),
        sa.Column('files_json', sa.Text(), nullable=False),
        sa.Column('first_punch_at', sa.DateTime(), nullable=True),
        sa.Column('last_punch_at', sa.DateTime(), nullable=True),
        sa.Column('punches_read', sa.Integer(), nullable=False),
        sa.Column('punches_imported', sa.Integer(), nullable=False),
        sa.Column('duplicates_skipped', sa.Integer(), nullable=False),
        sa.Column('employees_added', sa.Integer(), nullable=False),
        sa.Column('employees_updated', sa.Integer(), nullable=False),
        sa.Column('unmatched_ids_json', sa.Text(), nullable=False),
        sa.Column('warnings_json', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['uploaded_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('security_attendance_imports', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_security_attendance_imports_created_at'), ['created_at'], unique=False)

    op.create_table(
        'security_attendance_punches',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('import_id', sa.Integer(), nullable=False),
        sa.Column('device_user_id', sa.String(length=24), nullable=False),
        sa.Column('punched_at', sa.DateTime(), nullable=False),
        sa.Column('status_code', sa.Integer(), nullable=False),
        sa.Column('verify_mode', sa.Integer(), nullable=False),
        sa.Column('field5', sa.Integer(), nullable=False),
        sa.Column('field6', sa.Integer(), nullable=False),
        sa.Column('source_file', sa.String(length=255), nullable=True),
        sa.Column('source_line', sa.Integer(), nullable=True),
        sa.Column('raw_line', sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(['import_id'], ['security_attendance_imports.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('device_user_id', 'punched_at', 'status_code', 'verify_mode', 'field5', 'field6',
                            name='uq_security_punch_identity'),
    )
    with op.batch_alter_table('security_attendance_punches', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_security_attendance_punches_import_id'), ['import_id'], unique=False)
        batch_op.create_index('ix_security_punch_user_time', ['device_user_id', 'punched_at'], unique=False)
        batch_op.create_index('ix_security_punch_time', ['punched_at'], unique=False)

    conn = op.get_bind()
    departments = sa.table('departments', sa.column('id', sa.Integer), sa.column('code', sa.String),
                           sa.column('name', sa.String), sa.column('active', sa.Boolean),
                           sa.column('sort_order', sa.Integer))
    sections = sa.table('sections', sa.column('id', sa.Integer), sa.column('department_id', sa.Integer),
                        sa.column('code', sa.String), sa.column('name', sa.String),
                        sa.column('active', sa.Boolean), sa.column('sort_order', sa.Integer))
    row = conn.execute(sa.select(departments.c.id).where(departments.c.code == 'security')).first()
    if row is None:
        conn.execute(departments.insert().values(code='security', name='Security', active=True, sort_order=2))
        department_id = conn.execute(sa.select(departments.c.id).where(departments.c.code == 'security')).scalar_one()
    else:
        department_id = row[0]
    if conn.execute(sa.select(sections.c.id).where(sections.c.code == 'security')).first() is None:
        conn.execute(sections.insert().values(
            department_id=department_id, code='security', name='Security', active=True, sort_order=0,
        ))


def downgrade():
    conn = op.get_bind()
    section_id = conn.execute(sa.text("SELECT id FROM sections WHERE code='security'")).scalar()
    if section_id is not None:
        conn.execute(sa.text("DELETE FROM user_section_access WHERE section_id=:id"), {"id": section_id})
        conn.execute(sa.text("DELETE FROM sections WHERE id=:id"), {"id": section_id})
    conn.execute(sa.text("DELETE FROM departments WHERE code='security' AND NOT EXISTS "
                         "(SELECT 1 FROM sections WHERE sections.department_id=departments.id)"))
    with op.batch_alter_table('security_attendance_punches', schema=None) as batch_op:
        batch_op.drop_index('ix_security_punch_time')
        batch_op.drop_index('ix_security_punch_user_time')
        batch_op.drop_index(batch_op.f('ix_security_attendance_punches_import_id'))
    op.drop_table('security_attendance_punches')
    with op.batch_alter_table('security_attendance_imports', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_security_attendance_imports_created_at'))
    op.drop_table('security_attendance_imports')
    with op.batch_alter_table('security_attendance_employees', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_security_attendance_employees_device_user_id'))
    op.drop_table('security_attendance_employees')
