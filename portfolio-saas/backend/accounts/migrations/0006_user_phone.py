from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0005_user_limit_multiplier")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="phone",
            field=models.CharField(blank=True, max_length=16, null=True, unique=True),
        ),
    ]
