# Pictures shown with an answer (decision 0041)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("conversations", "0004_message_unanswered"),
    ]

    operations = [
        migrations.AddField(
            model_name="message",
            name="images",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
