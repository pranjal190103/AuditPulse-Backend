import secrets

from django.db import migrations, models

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def give_shared_audits_a_code(apps, schema_editor):
    """Audits that already have a client link get a short /audit/<code>/ link too."""
    Audit = apps.get_model("audits", "Audit")
    used = set(Audit.objects.exclude(share_code=None).values_list("share_code", flat=True))
    for audit in Audit.objects.filter(share_token__isnull=False, share_code=None):
        code = None
        while code is None or code in used:
            code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        used.add(code)
        audit.share_code = code
        audit.save(update_fields=["share_code"])


class Migration(migrations.Migration):

    dependencies = [
        ("audits", "0009_audit_version"),
    ]

    operations = [
        migrations.AddField(
            model_name="audit",
            name="share_code",
            field=models.CharField(blank=True, editable=False, max_length=8, null=True, unique=True),
        ),
        migrations.RunPython(give_shared_audits_a_code, migrations.RunPython.noop),
    ]
