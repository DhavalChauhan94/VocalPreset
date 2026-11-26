"""append-only ledger/audit + starter price packs

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # Default privileges give the app role UPDATE/DELETE on every table; take them back where history must not change.
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON vp.credit_ledger, vp.audit_log FROM vocalpreset_app")
    op.execute("REVOKE TRUNCATE ON ALL TABLES IN SCHEMA vp FROM vocalpreset_app")
    op.execute("REVOKE ALL ON vp.alembic_version FROM vocalpreset_app")
    # Starter packs (placeholders; change them in the admin panel). price in paise: 4900 = Rs 49.
    op.execute("""INSERT INTO vp.plans (id, name, credits, price_paise, sort) VALUES
        ('single', '1 mix', 1, 4900, 1),
        ('pack5',  '5 mixes', 5, 19900, 2),
        ('pack15', '15 mixes', 15, 49900, 3)
        ON CONFLICT (id) DO NOTHING""")


def downgrade():
    op.execute("DELETE FROM vp.plans WHERE id IN ('single','pack5','pack15')")
    op.execute("GRANT UPDATE, DELETE ON vp.credit_ledger, vp.audit_log TO vocalpreset_app")
