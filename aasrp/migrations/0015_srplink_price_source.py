# Django
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aasrp", "0014_automatic_fit_matching"),
    ]

    operations = [
        migrations.AddField(
            model_name="srplink",
            name="price_source",
            field=models.CharField(
                choices=[
                    ("staging", "Staging only"),
                    ("jita", "Jita only"),
                    ("fallback", "Staging with Jita fallback"),
                ],
                db_default="staging",
                default="staging",
                max_length=10,
                verbose_name="Price source",
            ),
        ),
    ]
