from decimal import Decimal, InvalidOperation
import difflib
import json
import os
import re

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Value
from django.db.models.functions import Greatest
from django.shortcuts import get_object_or_404, redirect, render
from django.http import JsonResponse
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
    # Search is handled asynchronously so natural-language queries can use Gemini.
    # Keep the catalog available in the page for instant client-side filtering.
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


_SEARCH_ALIASES = {
    "pang kape": ("coffee", "nescafe", "kopiko", "great taste"),
    "kape": ("coffee", "nescafe", "kopiko", "great taste"),
    "bugas": ("rice",), "kan on": ("rice",), "humay": ("rice",),
    "asukal": ("sugar",), "tubig": ("water",), "gatas": ("milk",),
    "itlog": ("egg",), "sabon": ("soap",), "panglaba": ("detergent", "laundry"),
    "mantika": ("oil",), "asin": ("salt",), "tinapay": ("bread",),
    "pandesal": ("bread",), "suka": ("vinegar",), "toyo": ("soy sauce",),
    "panghugas": ("dishwashing", "dish soap"), "panglinis": ("cleaner",),
    "posporo": ("matches",), "kandila": ("candle",),
}


def _normalise_search_text(value):
    value = (value or "").lower().replace("-", " ")
    return " ".join(re.sub(r"[^a-z0-9\\s]", " ", value).split())


def _local_product_matches(query, catalog):
    normalized = _normalise_search_text(query)
    expanded = [normalized]
    for phrase, aliases in _SEARCH_ALIASES.items():
        if phrase in normalized:
            expanded.extend(aliases)

    scored = []
    query_tokens = set(" ".join(expanded).split())
    for product in catalog:
        name = _normalise_search_text(product["name"])
        category = _normalise_search_text(product["category"])
        combined = f"{name} {category}"
        score = 0.0
        if normalized and normalized in name:
            score = 1.0
        elif any(alias in combined for alias in expanded[1:]):
            score = 0.94
        else:
            name_tokens = set(combined.split())
            overlap = len(query_tokens & name_tokens)
            if overlap:
                score = 0.55 + min(0.3, overlap / max(len(query_tokens), 1) * 0.3)
            score = max(score, difflib.SequenceMatcher(None, normalized, name).ratio() * 0.72)
            if len(query_tokens) > 1:
                score = max(score, difflib.SequenceMatcher(
                    None, " ".join(sorted(query_tokens)), name
                ).ratio() * 0.65)
        if score >= 0.28:
            scored.append((score, product))
    scored.sort(key=lambda item: (-item[0], item[1]["name"].lower()))
    matches = [item[1] for item in scored[:12]]
    suggestions = [item[1] for item in scored[12:17]]
    if not matches and scored:
        suggestions = [item[1] for item in scored[:5]]
    return matches, suggestions


@require_POST
def smart_product_search(request):
    """Find catalog products from English, Filipino, Cebuano, or misspelled queries."""
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid search request."}, status=400)

    query = (payload.get("query") or "").strip()[:120]
    category_id = str(payload.get("category") or "").strip()
    if not query:
        return JsonResponse({"ids": [], "suggestions": [], "source": "local"})

    products_qs = Product.objects.filter(is_active=True).select_related("category")
    if category_id.isdigit():
        products_qs = products_qs.filter(category_id=int(category_id))
    catalog = [
        {"id": p.id, "name": p.name, "category": p.category.name if p.category else ""}
        for p in products_qs.order_by("name")[:500]
    ]
    if not catalog:
        return JsonResponse({"ids": [], "suggestions": [], "source": "local"})

    matched, suggested = _local_product_matches(query, catalog)
    source = "local"
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if api_key:
        try:
            from google import genai

            schema = {
                "type": "OBJECT",
                "properties": {
                    "matched_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    "suggested_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                },
                "required": ["matched_ids", "suggested_ids"],
            }
            prompt = (
                "You are a multilingual product finder for a Philippine sari-sari store. "
                "Understand English, Filipino/Tagalog, Cebuano/Bisaya, informal phrases, "
                "phonetic spellings, and misspellings. Match the customer's query to ONLY "
                "the products in the supplied catalog. For example, 'pang kape' can mean "
                "coffee. Never invent products or IDs. Return the best matching product "
                "IDs, ordered by relevance, and up to five plausible alternatives if the "
                "match is uncertain. Do not infer or change prices or stock.\n"
                f"Customer query: {query}\n"
                f"Catalog: {json.dumps(catalog, ensure_ascii=False)}"
            )
            client = genai.Client(api_key=api_key)
            response = client.models.generate_content(
                model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
                contents=prompt,
                config={
                    "temperature": 0.1,
                    "response_mime_type": "application/json",
                    "response_schema": schema,
                },
            )
            result = json.loads(response.text or "{}")
            valid_ids = {item["id"] for item in catalog}
            match_ids = [
                int(value) for value in result.get("matched_ids", [])
                if str(value).isdigit() and int(value) in valid_ids
            ][:12]
            suggestion_ids = [
                int(value) for value in result.get("suggested_ids", [])
                if str(value).isdigit() and int(value) in valid_ids and int(value) not in match_ids
            ][:5]
            by_id = {item["id"]: item for item in catalog}
            if match_ids:
                matched = [by_id[value] for value in match_ids]
                suggested = [by_id[value] for value in suggestion_ids]
                source = "gemini"
        except Exception:
            # Keep product search usable if the free API quota is reached or unavailable.
            pass

    return JsonResponse({
        "ids": [item["id"] for item in matched],
        "suggestions": [{"id": item["id"], "name": item["name"]} for item in suggested[:5]],
        "source": source,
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
