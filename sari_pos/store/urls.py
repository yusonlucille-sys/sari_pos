from django.urls import path
from . import views

urlpatterns = [
    path("", views.pos, name="pos"),
    path("smart-search/", views.smart_product_search, name="smart_product_search"),
    path("login/", views.login_page, name="login"),
    path("instant-login/", views.instant_login, name="instant_login"),
    path("logout/", views.logout_view, name="logout"),
    path("add-to-cart/<int:pk>/", views.add_to_cart, name="add_to_cart"),
    path("set-qty/<int:pk>/", views.set_qty, name="set_qty"),
    path("remove-from-cart/<int:pk>/", views.remove_from_cart, name="remove_from_cart"),
    path("clear-cart/", views.clear_cart, name="clear_cart"),
    path("checkout/", views.checkout, name="checkout"),
    path("receipt/<int:pk>/", views.receipt, name="receipt"),
    path("sales/", views.sales_list, name="sales_list"),
    path("price-checker/", views.price_checker, name="price_checker"),
    path("products/", views.product_list, name="product_list"),
    path("products/add/", views.add_product, name="add_product"),
    path("products/edit/<int:pk>/", views.edit_product, name="edit_product"),
    path("products/delete/<int:pk>/", views.delete_product, name="delete_product"),
    path("categories/", views.category_list, name="category_list"),
    path("categories/add/", views.add_category, name="add_category"),
    path("categories/edit/<int:pk>/", views.edit_category, name="edit_category"),
    path("categories/delete/<int:pk>/", views.delete_category, name="delete_category"),
]
