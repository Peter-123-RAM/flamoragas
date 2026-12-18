
from django.urls import path
from . import views


app_name = 'payments'


urlpatterns = [

    # -----------------------------------------------------
    # CUSTOMER PAYMENT PAGE
    # -----------------------------------------------------

    path(
        'order/<int:order_id>/',
        views.payment_page,
        name='pay'
    ),

    # -----------------------------------------------------
    # PAYMENT SUCCESS PAGE
    # -----------------------------------------------------

    path(
        'success/<uuid:payment_reference>/',
        views.payment_success,
        name='success'
    ),

    # -----------------------------------------------------
    # PAYMENT FAILURE PAGE
    # -----------------------------------------------------

    path(
        'failed/<uuid:payment_reference>/',
        views.payment_failed,
        name='failed'
    ),

    # -----------------------------------------------------
    # AUTOMATIC PAYMENT STATUS CHECKING
    # -----------------------------------------------------

    path(
        'status/<uuid:payment_reference>/',
        views.payment_status_api,
        name='payment_status'
    ),

    # -----------------------------------------------------
    # CUSTOMER PAYMENT HISTORY
    # -----------------------------------------------------

    path(
        'history/',
        views.payment_history,
        name='history'
    ),

    # -----------------------------------------------------
    # SAFARICOM DARAJA CALLBACK
    # -----------------------------------------------------

    path(
        'mpesa/callback/',
        views.mpesa_callback,
        name='mpesa_callback'
    ),

]
