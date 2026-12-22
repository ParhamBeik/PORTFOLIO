"""Drop the workflow-ledger indexes nothing reads.

Each ledger row updated 18 indexes. Over 1.95M inserts on production these 11
served 92 scans between them, while the inserts wrote 37 GB of WAL. No row is
touched. CONCURRENTLY, because every task writes this table and a plain DROP
INDEX queued behind a long read would block all of them.
"""

from django.db import migrations, models

TABLE = "marketdata_workflowrun"
# (index, definition) -- the definition only serves the reverse migration.
UNUSED = [
    ("marketdata_workflowrun_workflow_d15eaad3", "(workflow)"),
    ("marketdata_workflowrun_workflow_d15eaad3_like", "(workflow varchar_pattern_ops)"),
    ("marketdata_workflowrun_task_id_1dfad474", "(task_id)"),
    ("marketdata_workflowrun_task_id_1dfad474_like", "(task_id varchar_pattern_ops)"),
    ("marketdata_workflowrun_correlation_id_81e479f1", "(correlation_id)"),
    ("marketdata_workflowrun_correlation_id_81e479f1_like", "(correlation_id varchar_pattern_ops)"),
    ("marketdata_workflowrun_endpoint_f8a9c560", "(endpoint)"),
    ("marketdata_workflowrun_endpoint_f8a9c560_like", "(endpoint varchar_pattern_ops)"),
    ("marketdata_workflowrun_error_code_de8e233f", "(error_code)"),
    ("marketdata_workflowrun_error_code_de8e233f_like", "(error_code varchar_pattern_ops)"),
    ("marketdata__endpoin_0a5ba5_idx", "(endpoint, symbol, created_at)"),
]


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("marketdata", "0030_wave4_indexes_and_backtest_integrity"),
    ]

    operations = [
        *(
            migrations.RunSQL(
                sql=f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"',
                reverse_sql=f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{TABLE}" {columns}',
            )
            for name, columns in UNUSED
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveIndex(
                    model_name="workflowrun", name="marketdata__endpoin_0a5ba5_idx",
                ),
                migrations.AlterField(
                    model_name="workflowrun", name="workflow",
                    field=models.CharField(max_length=80),
                ),
                migrations.AlterField(
                    model_name="workflowrun", name="task_id",
                    field=models.CharField(blank=True, default="", max_length=64),
                ),
                migrations.AlterField(
                    model_name="workflowrun", name="correlation_id",
                    field=models.CharField(blank=True, default="", max_length=64),
                ),
                migrations.AlterField(
                    model_name="workflowrun", name="endpoint",
                    field=models.CharField(blank=True, default="", max_length=80),
                ),
                migrations.AlterField(
                    model_name="workflowrun", name="error_code",
                    field=models.CharField(blank=True, default="", max_length=80),
                ),
            ],
        ),
    ]
