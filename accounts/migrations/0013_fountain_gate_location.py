from django.contrib.auth.hashers import make_password
from django.db import migrations, models
import django.db.models.deletion


def create_fountain_gate(apps, schema_editor):
    Location = apps.get_model("accounts", "Location")
    User = apps.get_model("accounts", "User")
    Invite = apps.get_model("accounts", "SouthlandShowcaseInvite")

    southland = Location.objects.get(code="southland")
    fountain_gate, _ = Location.objects.update_or_create(
        code="fountaingate",
        defaults={
            "name": "Little Amigos Fountain Gate",
            "timezone": "Australia/Sydney",
        },
    )
    Invite.objects.filter(location__isnull=True).update(location=southland)

    user, created = User.objects.update_or_create(
        email="fountaingate@littleamigos.com",
        defaults={
            "display_name": "Little Amigos Fountain Gate",
            "role": "staff",
            "location": fountain_gate,
            "is_active": True,
            "is_staff": False,
            "is_superuser": False,
            "password_reset_required": True,
        },
    )
    if created:
        user.password = make_password(None)
        user.save(update_fields=("password",))


class Migration(migrations.Migration):
    dependencies = [("accounts", "0012_southlandshowcaseinvite_question_resolved_at")]

    operations = [
        migrations.AlterField(
            model_name="location",
            name="code",
            field=models.CharField(
                choices=[
                    ("southland", "Little Amigos Southland"),
                    ("fountaingate", "Little Amigos Fountain Gate"),
                    ("canberra", "Little Amigos Canberra"),
                ],
                max_length=20,
                unique=True,
            ),
        ),
        migrations.AddField(
            model_name="southlandshowcaseinvite",
            name="location",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="party_guide_invites",
                to="accounts.location",
            ),
        ),
        migrations.RunPython(create_fountain_gate, migrations.RunPython.noop),
    ]
