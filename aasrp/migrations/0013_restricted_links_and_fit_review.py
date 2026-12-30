# Django
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aasrp", "0012_fleet_debrief_link"),
        ("groupmanagement", "0022_refactor_audit"),
    ]

    operations = [
        migrations.AddField(
            model_name="srplink",
            name="allowed_groups",
            field=models.ManyToManyField(
                blank=True,
                related_name="+",
                to="groupmanagement.group",
                verbose_name="Eligible groups",
            ),
        ),
        migrations.AddField(
            model_name="srplink",
            name="fittings_doctrine_id",
            field=models.PositiveBigIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="srplink",
            name="group_restricted",
            field=models.BooleanField(db_default=False, default=False, editable=False),
        ),
        migrations.AddField(
            model_name="srplink",
            name="staging_location_id",
            field=models.PositiveBigIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="srprequest",
            name="fitted_items",
            field=models.JSONField(editable=False, null=True),
        ),
    ]
