from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("perf", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="DailyUsage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("day", models.DateField()),
                (
                    "event",
                    models.CharField(
                        choices=[
                            ("visit", "A browser's first visit, signed out"),
                            ("demo", "Opened the example portfolio"),
                            ("signup", "Confirmed a new account"),
                            ("returned", "Came back in week two (on the day of the first visit)"),
                        ],
                        max_length=16,
                    ),
                ),
                ("count", models.PositiveIntegerField(default=0)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("day", "event"), name="uniq_daily_usage")],
            },
        ),
    ]
