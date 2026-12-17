from django.db import migrations, models
from django.db.models import Q
from django.db.models.functions import Lower, Trim
import django.db.models.deletion


def reject_existing_duplicate_product_names(apps, schema_editor):
    Product = apps.get_model("store", "Product")
    alias = schema_editor.connection.alias
    seen, duplicates = {}, set()
    for product in Product.objects.using(alias).only("id", "name").iterator():
        normalized = (product.name or "").strip().casefold()
        if normalized in seen:
            duplicates.add(normalized)
        else:
            seen[normalized] = product.id
    if duplicates:
        examples = ", ".join(sorted(duplicates)[:10])
        raise RuntimeError(
            "Cannot add the unique product-name constraint because duplicate names "
            f"already exist (case-insensitive): {examples}. Rename or merge them manually, then rerun migrations."
        )


class Migration(migrations.Migration):
    dependencies = [("store", "0002_alter_product_is_active")]

    operations = [
        migrations.CreateModel(
            name="Category",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80)),
                ("description", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddField(
            model_name="product",
            name="category",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="products", to="store.category"),
        ),
        migrations.RunPython(reject_existing_duplicate_product_names, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.UniqueConstraint(Lower(Trim("name")), name="uniq_product_name_case_insensitive"),
        ),
        migrations.AddConstraint(
            model_name="category",
            constraint=models.UniqueConstraint(Lower(Trim("name")), name="uniq_category_name_case_insensitive"),
        ),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.CheckConstraint(condition=Q(price__gt=0), name="product_price_must_be_positive"),
        ),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.CheckConstraint(condition=Q(stock__gte=0), name="product_stock_must_not_be_negative"),
        ),
    ]
