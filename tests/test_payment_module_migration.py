import importlib.util
from io import StringIO
from pathlib import Path
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


def test_payment_migration_compiles_for_postgresql_and_merges_existing_heads():
    path = Path(__file__).resolve().parents[1] / 'alembic/versions/p5a8c1e4b7d0_payment_module.py'
    spec = importlib.util.spec_from_file_location('payment_module_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = StringIO()
    context = MigrationContext.configure(dialect_name='postgresql', opts={'as_sql': True, 'output_buffer': output})
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    sql = output.getvalue()
    for table in ('pay_payment_evidence', 'pay_agreements', 'pay_subscription_plans', 'pay_subscriptions',
                  'pay_subscription_cycles', 'pay_method_setups', 'pay_bank_links', 'pay_gateway_connections', 'pay_payout_attempts'):
        assert f'CREATE TABLE {table}' in sql
        assert f'DROP TABLE {table}' in sql
    assert 'recurring_ready BOOLEAN DEFAULT false NOT NULL' in sql
    assert 'uq_pay_subscription_cycle' in sql
    assert 'fk_pay_saved_method_bank_link' in sql
    scripts = ScriptDirectory.from_config(Config('alembic.ini'))
    heads = scripts.get_heads()
    assert len(heads) == 1                       # one head, and the payment module merge is in its history (later migrations may sit on top of it)
    assert migration.revision in {r.revision for r in scripts.iterate_revisions(heads[0], 'base')}
