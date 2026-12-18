
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render

from accounts.models import User
from orders.models import Order
from .models import Delivery
from .forms import DeliveryAssignmentForm, DeliveryStatusUpdateForm


# =========================================================
# ACCESS CONTROL
# =========================================================

def is_admin(user):
    return (
        user.is_authenticated
        and (
            user.is_superuser
            or user.role == User.Role.ADMIN
        )
    )


def admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):

        if not is_admin(request.user):
            raise PermissionDenied(
                'Only administrators can access this page.'
            )

        return view_func(request, *args, **kwargs)

    return wrapper


def rider_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):

        if (
            request.user.role != User.Role.RIDER
            or not request.user.is_active
        ):
            raise PermissionDenied(
                'Only active registered riders can access this page.'
            )

        return view_func(request, *args, **kwargs)

    return wrapper


# =========================================================
# HELPER FUNCTIONS
# =========================================================

def show_validation_error(request, error):
    """Display Django validation errors as messages."""

    if hasattr(error, 'messages'):
        for error_message in error.messages:
            messages.error(request, error_message)
    else:
        messages.error(request, str(error))


def rider_can_view_delivery(delivery, user):
    """
    A rider can only view a delivery after payment has
    activated it and its status is no longer PENDING.
    """

    return (
        delivery.rider_id == user.id
        and user.role == User.Role.RIDER
        and user.is_active
        and delivery.status != Delivery.Status.PENDING
    )


def get_delivery_for_user(pk, user):
    """
    Retrieve a delivery only when the requesting user
    is authorized to access it.
    """

    delivery = get_object_or_404(
        Delivery.objects.select_related(
            'order',
            'order__customer',
            'order__vendor',
            'rider'
        ).prefetch_related(
            'order__items'
        ),
        pk=pk
    )

    is_customer = (
        delivery.order.customer_id == user.id
    )

    is_rider = rider_can_view_delivery(
        delivery,
        user
    )

    is_vendor = (
        delivery.order.vendor.owner_id == user.id
        and user.role == User.Role.VENDOR
    )

    if not (
        is_admin(user)
        or is_customer
        or is_rider
        or is_vendor
    ):
        raise PermissionDenied(
            'You are not allowed to access this delivery.'
        )

    return delivery


# =========================================================
# RIDER DELIVERY QUERY
# =========================================================

def get_rider_deliveries(user):
    """
    Retrieve deliveries visible to a rider.

    PENDING deliveries are excluded because they may
    represent orders that have not yet been paid.
    """

    return Delivery.objects.filter(
        rider=user
    ).exclude(
        status=Delivery.Status.PENDING
    ).select_related(
        'order',
        'order__customer',
        'order__vendor'
    )


# =========================================================
# DELIVERY DASHBOARD
# =========================================================

@login_required
def delivery_dashboard(request):

    user = request.user

    # -----------------------------------------------------
    # ADMINISTRATOR DASHBOARD
    # -----------------------------------------------------

    if is_admin(user):

        deliveries = Delivery.objects.select_related(
            'order',
            'order__customer',
            'order__vendor',
            'rider'
        )

        context = {
            'total_deliveries': deliveries.count(),

            'pending_deliveries': deliveries.filter(
                status=Delivery.Status.PENDING
            ).count(),

            'assigned_deliveries': deliveries.filter(
                status=Delivery.Status.ASSIGNED
            ).count(),

            'in_transit_deliveries': deliveries.filter(
                status__in=[
                    Delivery.Status.PICKED_UP,
                    Delivery.Status.IN_TRANSIT,
                ]
            ).count(),

            'completed_deliveries': deliveries.filter(
                status=Delivery.Status.DELIVERED
            ).count(),

            'failed_deliveries': deliveries.filter(
                status=Delivery.Status.FAILED
            ).count(),

            'recent_deliveries': deliveries.order_by(
                '-created_at'
            )[:10],

            'available_riders': User.objects.filter(
                role=User.Role.RIDER,
                is_active=True
            ).count(),

            'delivery_statuses': deliveries.values(
                'status'
            ).annotate(
                total=Count('id')
            ).order_by('status'),
        }

        return render(
            request,
            'delivery_dashboard.html',
            context
        )

    # -----------------------------------------------------
    # RIDER DASHBOARD
    # -----------------------------------------------------

    if (
        user.role == User.Role.RIDER
        and user.is_active
    ):

        deliveries = get_rider_deliveries(user)

        context = {
            'total_deliveries': deliveries.count(),

            # Assigned deliveries awaiting rider pickup.
            'pending_deliveries': deliveries.filter(
                status=Delivery.Status.ASSIGNED
            ).count(),

            'in_transit_deliveries': deliveries.filter(
                status__in=[
                    Delivery.Status.PICKED_UP,
                    Delivery.Status.IN_TRANSIT,
                ]
            ).count(),

            'completed_deliveries': deliveries.filter(
                status=Delivery.Status.DELIVERED
            ).count(),

            'failed_deliveries': deliveries.filter(
                status=Delivery.Status.FAILED
            ).count(),

            'recent_deliveries': deliveries.order_by(
                '-created_at'
            )[:10],
        }

        return render(
            request,
            'delivery_dashboard.html',
            context
        )

    raise PermissionDenied(
        'You do not have permission to access the delivery dashboard.'
    )


# =========================================================
# RIDER ASSIGNED DELIVERIES
# =========================================================

@rider_required
def assigned_deliveries(request):

    deliveries = get_rider_deliveries(
        request.user
    )

    status_filter = request.GET.get(
        'status',
        ''
    ).strip()

    if status_filter in Delivery.Status.values:

        deliveries = deliveries.filter(
            status=status_filter
        )

    search_query = request.GET.get(
        'q',
        ''
    ).strip()

    if search_query:

        deliveries = deliveries.filter(
            Q(recipient_name__icontains=search_query)
            | Q(delivery_phone__icontains=search_query)
            | Q(delivery_address__icontains=search_query)
            | Q(delivery_town__icontains=search_query)
            | Q(tracking_number__icontains=search_query)
            | Q(order__order_number__icontains=search_query)
        )

    context = {
        'deliveries': deliveries.order_by('-created_at'),
        'status_filter': status_filter,
        'search_query': search_query,
    }

    return render(
        request,
        'assigned_deliveries.html',
        context
    )


# =========================================================
# DELIVERY DETAIL
# =========================================================

@login_required
def delivery_detail(request, pk):

    delivery = get_delivery_for_user(
        pk,
        request.user
    )

    user = request.user

    is_user_admin = is_admin(user)

    is_customer = (
        delivery.order.customer_id == user.id
    )

    is_rider = rider_can_view_delivery(
        delivery,
        user
    )

    is_vendor = (
        delivery.order.vendor.owner_id == user.id
        and user.role == User.Role.VENDOR
    )

    can_manage_delivery = (
        is_user_admin or is_vendor
    )

    assignment_form = None
    status_form = None

    # -----------------------------------------------------
    # VENDOR OR ADMIN RIDER ASSIGNMENT FORM
    # -----------------------------------------------------

    if (
        can_manage_delivery
        and delivery.is_rider_delivery
    ):

        assignment_form = DeliveryAssignmentForm(
            instance=delivery
        )

    # -----------------------------------------------------
    # HANDLE POST REQUESTS
    # -----------------------------------------------------

    if request.method == 'POST':

        action = request.POST.get(
            'action',
            ''
        ).strip()

        # -------------------------------------------------
        # CHANGE DELIVERY METHOD
        # -------------------------------------------------

        if action == 'choose_delivery_method':

            if not can_manage_delivery:
                raise PermissionDenied(
                    'Only the responsible vendor or administrator '
                    'can change the delivery method.'
                )

            selected_method = request.POST.get(
                'delivery_method',
                ''
            ).strip()

            if selected_method not in [
                Order.DeliveryMethod.VENDOR,
                Order.DeliveryMethod.RIDER,
            ]:

                messages.error(
                    request,
                    'Please select a valid delivery method.'
                )

            else:

                try:

                    with transaction.atomic():

                        order = Order.objects.select_for_update().get(
                            pk=delivery.order_id
                        )

                        current_delivery = (
                            Delivery.objects.select_for_update().get(
                                pk=delivery.pk
                            )
                        )

                        if (
                            order.payment_status
                            != Order.PaymentStatus.PAID
                        ):
                            raise ValidationError(
                                'The order must be paid before its '
                                'delivery method can be changed.'
                            )

                        if (
                            current_delivery.status
                            != Delivery.Status.PENDING
                        ):
                            raise ValidationError(
                                'The delivery method can only be changed '
                                'while the delivery is pending.'
                            )

                        order.delivery_method = selected_method

                        order.save(
                            update_fields=[
                                'delivery_method',
                                'updated_at',
                            ]
                        )

                        if (
                            selected_method
                            == Order.DeliveryMethod.VENDOR
                        ):

                            current_delivery.rider = None

                            current_delivery.save(
                                update_fields=[
                                    'rider',
                                    'updated_at',
                                ]
                            )

                    messages.success(
                        request,
                        'Delivery method successfully updated.'
                    )

                    return redirect(
                        'deliveries:delivery_detail',
                        pk=delivery.pk
                    )

                except (ValidationError, ValueError) as error:
                    show_validation_error(request, error)

        # -------------------------------------------------
        # ASSIGN RIDER
        # -------------------------------------------------

        elif action == 'assign_rider':

            if not can_manage_delivery:
                raise PermissionDenied(
                    'Only the responsible vendor or administrator '
                    'can assign a rider.'
                )

            delivery.refresh_from_db()

            if not delivery.is_rider_delivery:

                messages.error(
                    request,
                    'Select Rider Delivery before assigning a rider.'
                )

            elif not delivery.is_paid:

                messages.error(
                    request,
                    'You cannot assign a rider to an unpaid order.'
                )

            elif delivery.status in [
                Delivery.Status.DELIVERED,
                Delivery.Status.FAILED,
                Delivery.Status.CANCELLED,
            ]:

                messages.error(
                    request,
                    'This delivery can no longer be reassigned.'
                )

            else:

                assignment_form = DeliveryAssignmentForm(
                    request.POST,
                    instance=delivery
                )

                if assignment_form.is_valid():

                    selected_rider = (
                        assignment_form.cleaned_data.get('rider')
                    )

                    if not selected_rider:

                        messages.error(
                            request,
                            'Please select a rider.'
                        )

                    elif not selected_rider.is_active:

                        messages.error(
                            request,
                            'The selected rider account is inactive.'
                        )

                    elif selected_rider.role != User.Role.RIDER:

                        messages.error(
                            request,
                            'Only registered riders can be assigned deliveries.'
                        )

                    else:

                        try:

                            delivery.assign_rider(
                                selected_rider
                            )

                            messages.success(
                                request,
                                'The delivery has been successfully '
                                'assigned to the rider.'
                            )

                            return redirect(
                                'deliveries:delivery_detail',
                                pk=delivery.pk
                            )

                        except (ValidationError, ValueError) as error:
                            show_validation_error(request, error)

        # -------------------------------------------------
        # VENDOR CONFIRMS DELIVERY
        # -------------------------------------------------

        elif action == 'mark_vendor_delivered':

            if not is_vendor:
                raise PermissionDenied(
                    'Only the vendor responsible for this order '
                    'can confirm vendor delivery.'
                )

            if not delivery.is_vendor_delivery:

                messages.error(
                    request,
                    'This order is not using Vendor Delivery.'
                )

            else:

                try:

                    delivery.mark_as_delivered(user)

                    messages.success(
                        request,
                        'Delivery successfully confirmed. '
                        'The order is now marked as Delivered.'
                    )

                    return redirect(
                        'deliveries:delivery_detail',
                        pk=delivery.pk
                    )

                except (ValidationError, ValueError) as error:
                    show_validation_error(request, error)

        # -------------------------------------------------
        # RIDER UPDATES DELIVERY STATUS
        # -------------------------------------------------

        elif action == 'update_status':

            if not is_rider:
                raise PermissionDenied(
                    'Only the assigned active rider can update this delivery.'
                )

            delivery.refresh_from_db()

            if delivery.rider_id != user.id:
                raise PermissionDenied(
                    'This delivery is no longer assigned to your account.'
                )

            if delivery.status == Delivery.Status.PENDING:
                raise PermissionDenied(
                    'This delivery is not yet activated for collection.'
                )

            status_form = DeliveryStatusUpdateForm(
                request.POST,
                instance=delivery
            )

            if status_form.is_valid():

                new_status = status_form.cleaned_data.get(
                    'status'
                )

                try:

                    if new_status == Delivery.Status.PICKED_UP:

                        delivery.mark_as_picked_up()

                    elif new_status == Delivery.Status.IN_TRANSIT:

                        delivery.mark_as_in_transit()

                    elif new_status == Delivery.Status.DELIVERED:

                        delivery.mark_as_delivered(user)

                    elif new_status == Delivery.Status.FAILED:

                        failure_reason = (
                            status_form.cleaned_data.get(
                                'failure_reason',
                                ''
                            )
                        )

                        delivery.mark_as_failed(
                            failure_reason
                        )

                    else:

                        raise ValidationError(
                            'This delivery status update is not allowed.'
                        )

                    messages.success(
                        request,
                        'Delivery status successfully updated.'
                    )

                    return redirect(
                        'deliveries:delivery_detail',
                        pk=delivery.pk
                    )

                except (ValidationError, ValueError) as error:
                    show_validation_error(request, error)

        else:

            messages.error(
                request,
                'Invalid delivery action.'
            )

    # -----------------------------------------------------
    # PREPARE RIDER STATUS FORM
    # -----------------------------------------------------

    if is_rider:

        status_form = status_form or DeliveryStatusUpdateForm(
            instance=delivery
        )

    # -----------------------------------------------------
    # REFRESH DELIVERY DATA
    # -----------------------------------------------------

    delivery.refresh_from_db()

    # -----------------------------------------------------
    # PAGE CONTEXT
    # -----------------------------------------------------

    context = {
        'delivery': delivery,

        'assignment_form': assignment_form,

        'status_form': status_form,

        'is_admin': is_user_admin,

        'is_rider': is_rider,

        'is_vendor': is_vendor,

        'is_customer': is_customer,

        'can_manage_delivery': can_manage_delivery,

        'can_confirm_vendor_delivery': (
            is_vendor
            and delivery.is_vendor_delivery
            and delivery.can_be_delivered
        ),

        'can_assign_rider': (
            can_manage_delivery
            and delivery.is_rider_delivery
            and delivery.is_paid
            and delivery.status not in [
                Delivery.Status.DELIVERED,
                Delivery.Status.FAILED,
                Delivery.Status.CANCELLED,
            ]
        ),
    }

    return render(
        request,
        'delivery_detail.html',
        context
    )


# =========================================================
# CUSTOMER DELIVERY TRACKING
# =========================================================

@login_required
def delivery_tracking(request, tracking_number):

    delivery = get_object_or_404(
        Delivery.objects.select_related(
            'order',
            'order__customer',
            'order__vendor',
            'rider'
        ),
        tracking_number=tracking_number
    )

    allowed = (
        is_admin(request.user)

        or delivery.order.customer_id == request.user.id

        or (
            delivery.order.vendor.owner_id == request.user.id
            and request.user.role == User.Role.VENDOR
        )

        or rider_can_view_delivery(
            delivery,
            request.user
        )
    )

    if not allowed:

        raise PermissionDenied(
            'You are not allowed to track this delivery.'
        )

    context = {
        'delivery': delivery,
    }

    return render(
        request,
        'delivery_tracking.html',
        context
    )


# =========================================================
# URL ACTION ALIASES
# =========================================================

assign_delivery = delivery_detail

update_delivery_status = delivery_detail
