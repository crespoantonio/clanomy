"""Add agent_session table with RLS

Revision ID: 0014_add_agent_session_table
Revises: 0013_paddle_subscriptions
Create Date: 2026-12-01 15:15:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0014_add_agent_session_table'
down_revision: Union[str, None] = '0013_paddle_subscriptions'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'agent_session',
        sa.Column('session_key', sa.String(length=120), nullable=False),
        sa.Column('family_id', sa.Uuid(), nullable=True),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column(
            'messages_json',
            sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'),
            nullable=False,
        ),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('session_key'),
    )
    op.create_index('ix_agent_session_family_id', 'agent_session', ['family_id'], unique=False)
    op.create_index('ix_agent_session_user_id', 'agent_session', ['user_id'], unique=False)
    op.create_index('ix_agent_session_updated_at', 'agent_session', ['updated_at'], unique=False)

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE agent_session ENABLE ROW LEVEL SECURITY;")
        op.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    REVOKE ALL ON TABLE agent_session FROM anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE ALL ON TABLE agent_session FROM authenticated;
                END IF;
            END
            $$;
        """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    GRANT ALL ON TABLE agent_session TO anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    GRANT ALL ON TABLE agent_session TO authenticated;
                END IF;
            END
            $$;
        """)
        op.execute("ALTER TABLE agent_session DISABLE ROW LEVEL SECURITY;")

    op.drop_index('ix_agent_session_updated_at', table_name='agent_session')
    op.drop_index('ix_agent_session_user_id', table_name='agent_session')
    op.drop_index('ix_agent_session_family_id', table_name='agent_session')
    op.drop_table('agent_session')
