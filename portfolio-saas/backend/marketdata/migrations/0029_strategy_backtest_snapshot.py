# Generated manually for StrategyBacktestSnapshot

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("marketdata", "0028_performance_indexes"),
    ]

    operations = [
        migrations.CreateModel(
            name="StrategyBacktestSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("symbol", models.CharField(db_index=True, max_length=64)),
                ("asset_class", models.CharField(blank=True, default="", max_length=32)),
                ("strategy_name", models.CharField(db_index=True, max_length=48)),
                ("window_days", models.PositiveSmallIntegerField()),
                ("params", models.JSONField(default=dict)),
                ("strategy_return", models.FloatField()),
                ("buy_and_hold_return", models.FloatField()),
                ("excess_return", models.FloatField()),
                ("sharpe_ratio", models.FloatField()),
                ("max_drawdown", models.FloatField()),
                ("win_rate", models.FloatField()),
                ("trades", models.PositiveIntegerField(default=0)),
                ("share_of_days_invested", models.FloatField(default=0.0)),
                ("observations", models.PositiveIntegerField(default=0)),
                ("computed_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-sharpe_ratio", "symbol"],
            },
        ),
        migrations.AddConstraint(
            model_name="strategybacktestsnapshot",
            constraint=models.UniqueConstraint(
                fields=("symbol", "strategy_name", "window_days"),
                name="uniq_strategy_backtest_snap",
            ),
        ),
        migrations.AddIndex(
            model_name="strategybacktestsnapshot",
            index=models.Index(
                fields=["strategy_name", "window_days", "-sharpe_ratio"],
                name="backtest_strat_win_sharpe_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="strategybacktestsnapshot",
            index=models.Index(
                fields=["symbol", "window_days"],
                name="backtest_sym_win_idx",
            ),
        ),
    ]
