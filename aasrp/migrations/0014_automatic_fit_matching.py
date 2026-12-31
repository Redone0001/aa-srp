# Django
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aasrp", "0013_restricted_links_and_fit_review"),
    ]

    operations = [
        migrations.AddField(
            model_name="srplink",
            name="doctrine_ids",
            field=models.JSONField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="srplink",
            name="matching_mode",
            # Keep name-based and explicitly pinned links scoped during upgrades.
            field=models.CharField(
                max_length=10, db_default="specific", default="specific"
            ),
        ),
        migrations.AlterField(
            model_name="srplink",
            name="matching_mode",
            field=models.CharField(
                choices=[
                    ("auto", "Automatic matching"),
                    ("selected", "Selected doctrines"),
                    ("specific", "Specific doctrine"),
                ],
                db_default="auto",
                default="auto",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="srprequest",
            name="approved_review",
            field=models.JSONField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="srprequest",
            name="fit_choice",
            field=models.JSONField(editable=False, null=True),
        ),
    ]
