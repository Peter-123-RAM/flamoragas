
from django.urls import path
from . import views

app_name = 'vendors'

urlpatterns = [

    # ----------------------------------------------
    # PUBLIC VENDOR DIRECTORY
    # ----------------------------------------------

    path(
        '',
        views.vendor_list,
        name='list'
    ),

    # ----------------------------------------------
    # VENDOR REGISTRATION
    # ----------------------------------------------

    path(
        'register/',
        views.vendor_register,
        name='register'
    ),

    # ----------------------------------------------
    # VENDOR REGISTRATION PAYMENT
    # ----------------------------------------------

    path(
        'application-submitted/',
        views.vendor_application_submitted,
        name='application_submitted'
    ),

    # ----------------------------------------------
    # VENDOR BUSINESS PROFILE
    # ----------------------------------------------

    path(
        'profile/',
        views.vendor_profile,
        name='profile'
    ),

    path(
        'profile/edit/',
        views.vendor_edit,
        name='edit'
    ),

    # ----------------------------------------------
    # VENDOR DASHBOARD
    # ----------------------------------------------

    path(
        'dashboard/',
        views.vendor_dashboard,
        name='dashboard'
    ),

    # ----------------------------------------------
    # VENDOR CUSTOMER ORDERS
    # ----------------------------------------------

    path(
        'orders/',
        views.vendor_orders,
        name='orders'
    ),

]
