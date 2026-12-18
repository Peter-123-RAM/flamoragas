
from django.urls import path

from . import views


app_name = 'accounts'


urlpatterns = [

    # =====================================================
    # ACCOUNT REGISTRATION AND AUTHENTICATION
    # =====================================================

    path(
        'register/',
        views.register_view,
        name='register'
    ),

    path(
        'login/',
        views.login_view,
        name='login'
    ),

    path(
        'logout/',
        views.logout_view,
        name='logout'
    ),

    # =====================================================
    # USER DASHBOARD
    # =====================================================

    path(
        'dashboard/',
        views.dashboard_view,
        name='dashboard'
    ),

    # =====================================================
    # USER PROFILE
    # =====================================================

    path(
        'profile/',
        views.profile_view,
        name='profile'
    ),

    path(
        'profile/edit/',
        views.edit_profile_view,
        name='edit_profile'
    ),

]
