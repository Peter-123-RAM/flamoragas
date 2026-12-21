
from django.urls import path
from . import views

app_name = 'products'

urlpatterns = [
    # Public product pages
    path('', views.product_list, name='list'),
    path('categories/', views.categories_view, name='categories'),
    path('<int:pk>/', views.product_detail, name='detail'),

    # Vendor product management
    path('add/', views.product_create, name='create'),
    path('<int:pk>/edit/', views.product_edit, name='edit'),

    # Vendor stock management
    path(
        '<int:pk>/stock/update/',
        views.update_product_stock,
        name='update_stock'
    ),

    # Remove from sale or restore
    path(
        '<int:pk>/availability/',
        views.toggle_product_availability,
        name='toggle_availability'
    ),
]
