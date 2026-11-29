"""Add composite indexes on CodalAnnouncement, CodalExtraction, and CodalCandidateFact."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("marketdata", "0027_compress_snapshot_hypertables"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="codalannouncement",
            index=models.Index(
                fields=["symbol", "date_publish", "time_publish"],
                name="codal_ann_sym_pub_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="codalcandidatefact",
            index=models.Index(
                fields=["fact_code", "verification_status"],
                name="codal_cand_code_ver_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="codalextraction",
            index=models.Index(
                fields=["parser_version"],
                name="codal_ext_parser_ver_idx",
            ),
        ),
    ]
