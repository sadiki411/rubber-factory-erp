from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0003_inventorytopup"),
        ("quality", "0021_supplement_delivery_adjustment"),
    ]
    operations = [
        migrations.AlterField(
            model_name="inventorybatch",
            name="source_type",
            field=models.CharField(choices=[
                ("OPENING", "期初盘点"), ("PRODUCTION_SURPLUS", "生产余量"),
                ("MANUAL", "手工入库"), ("CUSTOMER_RETURN", "客户退货"), ("OTHER", "其他"),
            ], default="MANUAL", max_length=30, verbose_name="入库来源"),
        ),
        migrations.AddField(
            model_name="inventorylocation",
            name="allows_multiple_containers",
            field=models.BooleanField(
                default=False,
                help_text="仅用于实体大框等一个物理格内需要分批存放、逐批出库的场景。",
                verbose_name="允许同格多容器",
            ),
        ),
        migrations.AddField(
            model_name="inventorybatch",
            name="source_return_case",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="inventory_receipt_batch",
                to="quality.qualityreworkcase",
            ),
        ),
        migrations.AddField(
            model_name="inventorybatch",
            name="customer_only",
            field=models.CharField(blank=True, default="", max_length=150, verbose_name="仅限客户"),
        ),
        migrations.AlterField(
            model_name="inventorycontainer",
            name="location",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="inventory_containers",
                to="inventory.inventorylocation",
            ),
        ),
        migrations.AddField(
            model_name="inventorycontainer",
            name="shared_location",
            field=models.BooleanField(default=False, editable=False),
        ),
        migrations.AddConstraint(
            model_name="inventorycontainer",
            constraint=models.UniqueConstraint(
                condition=models.Q(shared_location=False),
                fields=("location",),
                name="inventory_one_container_per_standard_location",
            ),
        ),
    ]
