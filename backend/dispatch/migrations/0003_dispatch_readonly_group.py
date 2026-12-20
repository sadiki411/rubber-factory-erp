from django.db import migrations


def ensure_group(apps, schema_editor):
    apps.get_model("auth", "Group").objects.using(schema_editor.connection.alias).get_or_create(
        name="品检派工与现场只读",
    )


class Migration(migrations.Migration):
    dependencies = [("dispatch", "0002_worklog_output_pieces_worklog_pack_count_and_more")]
    operations = [migrations.RunPython(ensure_group, migrations.RunPython.noop)]
