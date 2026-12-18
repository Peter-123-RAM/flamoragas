
from django.urls import path

from . import views


app_name = 'deliveries'


urlpatterns = [

    # -------------------------------------------------
    # DELIVERY DASHBOARD
    # -------------------------------------------------

    path(
        'dashboard/',
        views.delivery_dashboard,
        name='dashboard'
    ),

    # -------------------------------------------------
    # RIDER ASSIGNED DELIVERIES
    # -------------------------------------------------

    path(
        'assigned/',
        views.assigned_deliveries,
        name='assigned_deliveries'
    ),

    # -------------------------------------------------
    # CUSTOMER DELIVERY TRACKING
    # -------------------------------------------------

    path(
        'track/<uuid:tracking_number>/',
        views.delivery_tracking,
        name='delivery_tracking'
    ),

    # -------------------------------------------------
    # ASSIGN RIDER
    # -------------------------------------------------

    path(
        '<int:pk>/assign/',
        views.assign_delivery,
        name='assign_delivery'
    ),

    # -------------------------------------------------
    # UPDATE DELIVERY STATUS
    # -------------------------------------------------

    path(
        '<int:pk>/update-status/',
        views.update_delivery_status,
        name='update_delivery_status'
    ),

    # -------------------------------------------------
    # VENDOR CONFIRMS DELIVERY
    # -------------------------------------------------

    path(
        '<int:pk>/mark-delivered/',
        views.delivery_detail,
        name='mark_vendor_delivered'
    ),

    # -------------------------------------------------
    # INDIVIDUAL DELIVERY DETAILS
    # -------------------------------------------------

    path(
        '<int:pk>/',
        views.delivery_detail,
        name='delivery_detail'
    ),

]
