"""Add composite CodalReport indexes and StrategyBacktestSnapshot.passes_integrity."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("marketdata", "0029_strategy_backtest_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="strategybacktestsnapshot",
            name="passes_integrity",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddIndex(
            model_name="codalreport",
            index=models.Index(
                fields=["status", "parser_version"],
                name="codal_rep_status_pver_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="codalreport",
            index=models.Index(
                fields=["status", "verification_status"],
                name="codal_rep_status_ver_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="strategybacktestsnapshot",
            index=models.Index(
                fields=["passes_integrity", "strategy_name", "window_days", "-sharpe_ratio"],
                name="backtest_int_strat_win_idx",
            ),
        ),
    ]
