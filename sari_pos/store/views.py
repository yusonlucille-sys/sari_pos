from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Value
from django.db.models.functions import Greatest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import Category, Product, Sale, SaleItem


def _cart_items(request):
    cart = request.session.get("cart", {})
    items, total = [], Decimal("0.00")
    try:
        product_ids = [int(key) for key in cart]
    except (TypeError, ValueError):
        product_ids = []
    for product in Product.objects.filter(id__in=product_ids, is_active=True):
        try:
            quantity = int(cart.get(str(product.id), 0))
        except (TypeError, ValueError):
            continue
        if quantity <= 0:
            continue
        subtotal = product.price * quantity
        total += subtotal
        items.append({"product": product, "qty": quantity, "subtotal": subtotal})
    return items, total


def _safe_next(request, fallback="pos"):
    next_url = request.POST.get("next", "")
    return next_url if next_url.startswith("/") else fallback


def _clean_name(value):
    return " ".join((value or "").split())


def pos(request):
    # Preserve the current one-tap demo login behavior.
    if not request.user.is_authenticated:
        user, _ = User.objects.get_or_create(username="pos_admin", defaults={"is_staff": True, "is_superuser": True})
        user.backend = "django.contrib.auth.backends.ModelBackend"
        login(request, user)
    query = request.GET.get("q", "").strip()
    category_id = request.GET.get("category", "").strip()
    products = Product.objects.filter(is_active=True).select_related("category")
    if query:
        products = products.filter(name__icontains=query)
    if category_id:
        products = products.filter(category_id=category_id)
    items, total = _cart_items(request)
    active_products = Product.objects.filter(is_active=True)
    shortage_products = active_products.filter(stock=0).select_related("category")
    return render(request, "store/pos.html", {
        "products": products, "categories": Category.objects.all(),
        "q": query, "selected_category": category_id,
        "items": items, "total": total,
        "total_products": active_products.count(),
        "shortage_products": shortage_products,
        "shortage_count": shortage_products.count(),
    })


@require_POST
def add_to_cart(request, pk):
    product = get_object_or_404(Product, pk=pk, is_active=True)
    cart = request.session.get("cart", {})
    key = str(product.id)
    cart[key] = min(int(cart.get(key, 0)) + 1, 999)
    request.session["cart"] = cart
    return redirect(_safe_next(request))


@require_POST
def set_qty(request, pk):
    cart = request.session.get("cart", {})
    try:
        quantity = int(request.POST.get("qty", "1"))
    except (TypeError, ValueError):
        quantity = 1
    if quantity <= 0:
        cart.pop(str(pk), None)
    else:
        cart[str(pk)] = min(quantity, 999)
    request.session["cart"] = cart
    return redirect("pos")


@require_POST
def remove_from_cart(request, pk):
    cart = request.session.get("cart", {})
    cart.pop(str(pk), None)
    request.session["cart"] = cart
    return redirect("pos")


@require_POST
def clear_cart(request):
    request.session["cart"] = {}
    return redirect("pos")


@require_POST
def checkout(request):
    items, total = _cart_items(request)
    if not items:
        messages.error(request, "Cart is empty.")
        return redirect("pos")
    try:
        cash = Decimal(request.POST.get("cash", "0"))
    except (InvalidOperation, TypeError, ValueError):
        messages.error(request, "Invalid cash amount.")
        return redirect("pos")
    if cash < total:
        messages.error(request, f"Cash ₱{cash} is less than total ₱{total}.")
        return redirect("pos")
    with transaction.atomic():
        sale = Sale.objects.create(total=total, cash=cash, change=cash - total)
        for item in items:
            product = item["product"]
            SaleItem.objects.create(sale=sale, product=product, name=product.name, price=product.price, quantity=item["qty"], subtotal=item["subtotal"])
            if product.stock > 0:
                Product.objects.filter(pk=product.pk).update(stock=Greatest(F("stock") - item["qty"], Value(0)))
    request.session["cart"] = {}
    return redirect("receipt", pk=sale.pk)


def receipt(request, pk):
    sale = get_object_or_404(Sale.objects.prefetch_related("items"), pk=pk)
    return render(request, "store/receipt.html", {"sale": sale})


def sales_list(request):
    return render(request, "store/sales.html", {"sales": Sale.objects.all()[:100]})


def price_checker(request):
    query = request.GET.get("q", "").strip()
    results = Product.objects.filter(is_active=True, name__icontains=query)[:30] if query else Product.objects.none()
    return render(request, "store/price_checker.html", {"q": query, "results": results})


def product_list(request):
    query = request.GET.get("q", "").strip()
    category_id = request.GET.get("category", "").strip()
    status = request.GET.get("status", "active")
    products = Product.objects.select_related("category").all()
    if query:
        products = products.filter(name__icontains=query)
    if category_id:
        products = products.filter(category_id=category_id)
    if status == "active":
        products = products.filter(is_active=True)
    elif status == "archived":
        products = products.filter(is_active=False)
    return render(request, "store/product_list.html", {
        "products": products, "categories": Category.objects.all(), "q": query,
        "selected_category": category_id, "status": status,
    })


def _product_form_context(product=None, form_data=None):
    return {"action": "Edit" if product else "Add", "product": product, "categories": Category.objects.all(), "form_data": form_data or {}}


def _save_product(request, product=None):
    name = _clean_name(request.POST.get("name"))
    unit = (request.POST.get("unit") or "pc").strip() or "pc"
    category_id = request.POST.get("category") or None
    try:
        price = Decimal(request.POST.get("price", ""))
        stock = int(request.POST.get("stock", "0"))
        category = get_object_or_404(Category, pk=category_id) if category_id else None
        if not name:
            raise ValueError("Product name is required.")
        if len(name) > 120 or len(unit) > 20:
            raise ValueError("Product name or unit is too long.")
        if price <= 0:
            raise ValueError("Price must be greater than zero.")
        if stock < 0:
            raise ValueError("Stock cannot be negative.")
        duplicates = Product.objects.filter(name__iexact=name)
        if product:
            duplicates = duplicates.exclude(pk=product.pk)
        if duplicates.exists():
            raise ValueError("A product with this name already exists.")
        if product is None:
            product = Product()
        product.name, product.category, product.price = name, category, price
        product.stock, product.unit = stock, unit
        product.save()
        messages.success(request, "Product saved successfully.")
        return True
    except (InvalidOperation, TypeError, ValueError) as error:
        messages.error(request, str(error) or "Enter valid product details.")
    except IntegrityError:
        messages.error(request, "A product with this name already exists.")
    return False


@ensure_csrf_cookie
@never_cache
def add_product(request):
    if request.method == "POST":
        if _save_product(request):
            return redirect("product_list")
        return render(request, "store/product_form.html", _product_form_context(form_data=request.POST))
    return render(request, "store/product_form.html", _product_form_context())


@ensure_csrf_cookie
@never_cache
def edit_product(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        if _save_product(request, product):
            return redirect("product_list")
        return render(request, "store/product_form.html", _product_form_context(product, request.POST))
    return render(request, "store/product_form.html", _product_form_context(product))


@require_POST
def delete_product(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if SaleItem.objects.filter(product=product).exists():
        product.is_active = False
        product.save(update_fields=["is_active", "updated_at"])
        messages.success(request, f"{product.name} was archived to preserve sales history.")
    else:
        product.delete()
        messages.success(request, "Product deleted successfully.")
    return redirect("product_list")


def category_list(request):
    categories = Category.objects.annotate(product_count=Count("products")).all()
    return render(request, "store/category_list.html", {"categories": categories})


def add_category(request):
    if request.method == "POST":
        name = _clean_name(request.POST.get("name"))
        description = (request.POST.get("description") or "").strip()
        if not name:
            messages.error(request, "Category name is required.")
        elif len(name) > 80:
            messages.error(request, "Category name must be 80 characters or fewer.")
        elif Category.objects.filter(name__iexact=name).exists():
            messages.error(request, "A category with this name already exists.")
        else:
            try:
                Category.objects.create(name=name, description=description)
                messages.success(request, "Category added successfully.")
                return redirect("category_list")
            except IntegrityError:
                messages.error(request, "A category with this name already exists.")
    return render(request, "store/category_form.html", {"action": "Add", "category": None})


def edit_category(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        name = _clean_name(request.POST.get("name"))
        description = (request.POST.get("description") or "").strip()
        if not name:
            messages.error(request, "Category name is required.")
        elif len(name) > 80:
            messages.error(request, "Category name must be 80 characters or fewer.")
        elif Category.objects.filter(name__iexact=name).exclude(pk=category.pk).exists():
            messages.error(request, "Another category already uses this name.")
        else:
            try:
                category.name, category.description = name, description
                category.save()
                messages.success(request, "Category updated successfully.")
                return redirect("category_list")
            except IntegrityError:
                messages.error(request, "Another category already uses this name.")
    return render(request, "store/category_form.html", {"action": "Edit", "category": category})


@require_POST
def delete_category(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if category.products.exists():
        messages.error(request, "This category still has products. Reassign or remove those products first.")
    else:
        category.delete()
        messages.success(request, "Category deleted successfully.")
    return redirect("category_list")


def login_page(request):
    if request.user.is_authenticated:
        return redirect("pos")
    return render(request, "store/login.html")


def instant_login(request):
    user, _ = User.objects.get_or_create(username="pos_admin", defaults={"is_staff": True, "is_superuser": True})
    user.backend = "django.contrib.auth.backends.ModelBackend"
    login(request, user)
    return redirect("pos")


@require_POST
def logout_view(request):
    logout(request)
    return redirect("login")
