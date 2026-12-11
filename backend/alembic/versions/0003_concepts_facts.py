"""Shared concepts and the eight structured fact tables."""

from alembic import op

from app.db_migrations import execute_sql_asset, execute_sql

revision = "0003_concepts_facts"
down_revision = "0002_notes_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute_sql_asset(op.get_bind(), "0003_concepts_facts.sql")


def downgrade() -> None:
    execute_sql(op.get_bind(), """
        DROP TABLE IF EXISTS consent_facts, instruction_facts, order_facts, procedure_facts,
          observation_facts, condition_facts, medication_facts, allergy_facts,
          concept_relations, concept_aliases, concepts CASCADE;
    """)
