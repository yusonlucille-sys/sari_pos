from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower, Trim


class Category(models.Model):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(Lower(Trim("name")), name="uniq_category_name_case_insensitive")]

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=120, db_index=True)
    category = models.ForeignKey(Category, related_name="products", null=True, blank=True, on_delete=models.SET_NULL)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.IntegerField(default=0)
    unit = models.CharField(max_length=20, default="pc")
    is_active = models.BooleanField(default=True, help_text="Uncheck to hide from POS and price checker")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(Lower(Trim("name")), name="uniq_product_name_case_insensitive"),
            models.CheckConstraint(condition=Q(price__gt=0), name="product_price_must_be_positive"),
            models.CheckConstraint(condition=Q(stock__gte=0), name="product_stock_must_not_be_negative"),
        ]

    def __str__(self):
        return f"{self.name} — ₱{self.price}"


class Sale(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    cash = models.DecimalField(max_digits=12, decimal_places=2)
    change = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Sale #{self.pk} — ₱{self.total}"


class SaleItem(models.Model):
    sale = models.ForeignKey(Sale, related_name="items", on_delete=models.CASCADE)
    product = models.ForeignKey(Product, null=True, on_delete=models.SET_NULL)
    name = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.PositiveIntegerField()
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)

    def __str__(self):
        return f"{self.quantity} × {self.name}"
