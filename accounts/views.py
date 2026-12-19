from django.shortcuts import render, redirect
from django.contrib import messages
from django.contrib.auth import login, logout, get_user_model
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.db.models import Sum

from .forms import RegisterForm, LoginForm, ProfileUpdateForm

from vendors.models import Vendor
from products.models import Product, ProductCategory
from orders.models import Order
from deliveries.models import Delivery


User = get_user_model()


# =========================================================
# CUSTOMER REGISTRATION
# =========================================================

def register_view(request):
    if request.user.is_authenticated:
        return redirect("accounts:dashboard")

    if request.method == "POST":
        form = RegisterForm(request.POST)

        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Your account has been created successfully. You can now log in."
            )
            return redirect("accounts:login")
    else:
        form = RegisterForm()

    return render(request, "register.html", {"form": form})


# =========================================================
# LOGIN
# =========================================================

def login_view(request):
    if request.user.is_authenticated:
        if request.user.role == User.Role.VENDOR:
            vendor = getattr(request.user, "vendor", None)

            if vendor and vendor.status == Vendor.Status.APPROVED:
                return redirect("vendors:dashboard")

            return redirect("vendors:profile")

        return redirect("accounts:dashboard")

    if request.method == "POST":
        form = LoginForm(request, data=request.POST)

        if form.is_valid():
            user = form.get_user()

            if user.role == User.Role.VENDOR:
                vendor = getattr(user, "vendor", None)

                if not vendor:
                    messages.error(
                        request,
                        "Your vendor profile could not be found. Please contact support."
                    )
                    return redirect("accounts:login")

                if vendor.status == Vendor.Status.PENDING:
                    messages.warning(
                        request,
                        "Your vendor application is still awaiting administrator approval."
                    )
                    return redirect("accounts:login")

                if vendor.status == Vendor.Status.REJECTED:
                    messages.error(
                        request,
                        "Your vendor application has not been approved. Please contact support."
                    )
                    return redirect("accounts:login")

                login(request, user)
                messages.success(
                    request,
                    f"Welcome back, {vendor.business_name}."
                )
                return redirect("vendors:dashboard")

            login(request, user)
            messages.success(
                request,
                f"Welcome back, {user.first_name or user.username}!"
            )
            return redirect("accounts:dashboard")
    else:
        form = LoginForm()

    return render(request, "login.html", {"form": form})


# =========================================================
# DASHBOARD
# =========================================================

@login_required
def dashboard_view(request):
    user = request.user
    context = {"dashboard_role": user.role}

    # -----------------------------------------------------
    # ADMINISTRATOR DASHBOARD
    # -----------------------------------------------------

    if user.role == User.Role.ADMIN or user.is_superuser:
        all_orders = Order.objects.all()
        paid_orders = all_orders.filter(
            payment_status=Order.PaymentStatus.PAID
        )
        all_deliveries = Delivery.objects.all()

        context.update({
            "total_users": User.objects.count(),
            "total_customers": User.objects.filter(
                role=User.Role.CUSTOMER
            ).count(),
            "total_riders": User.objects.filter(
                role=User.Role.RIDER
            ).count(),

            "total_vendors": Vendor.objects.count(),
            "approved_vendors": Vendor.objects.filter(
                status=Vendor.Status.APPROVED
            ).count(),
            "pending_vendors": Vendor.objects.filter(
                status=Vendor.Status.PENDING
            ).count(),
            "rejected_vendors": Vendor.objects.filter(
                status=Vendor.Status.REJECTED
            ).count(),

            "total_products": Product.objects.count(),
            "available_products": Product.objects.filter(
                is_available=True
            ).count(),
            "out_of_stock_products": Product.objects.filter(
                stock_quantity=0
            ).count(),
            "total_categories": ProductCategory.objects.count(),

            "total_orders": all_orders.count(),
            "pending_orders": all_orders.filter(
                status=Order.Status.PENDING
            ).count(),
            "processing_orders": all_orders.filter(
                status=Order.Status.PROCESSING
            ).count(),
            "completed_orders": all_orders.filter(
                status=Order.Status.COMPLETED
            ).count(),
            "cancelled_orders": all_orders.filter(
                status=Order.Status.CANCELLED
            ).count(),

            "paid_orders": paid_orders.count(),
            "unpaid_orders": all_orders.filter(
                payment_status=Order.PaymentStatus.UNPAID
            ).count(),
            "total_revenue": paid_orders.aggregate(
                total=Sum("total_amount")
            )["total"] or 0,

            "total_deliveries": all_deliveries.count(),
            "pending_deliveries": all_deliveries.filter(
                status=Delivery.Status.PENDING
            ).count(),
            "active_deliveries": all_deliveries.filter(
                status__in=[
                    Delivery.Status.ASSIGNED,
                    Delivery.Status.PICKED_UP,
                    Delivery.Status.IN_TRANSIT,
                ]
            ).count(),
            "completed_deliveries": all_deliveries.filter(
                status=Delivery.Status.DELIVERED
            ).count(),
            "failed_deliveries": all_deliveries.filter(
                status=Delivery.Status.FAILED
            ).count(),

            "recent_orders": all_orders.select_related(
                "customer", "vendor"
            ).order_by("-created_at")[:5],
            "recent_vendors": Vendor.objects.select_related(
                "owner"
            ).order_by("-id")[:5],
            "recent_deliveries": all_deliveries.select_related(
                "order", "order__customer", "order__vendor", "rider"
            ).order_by("-created_at")[:5],
        })

    # -----------------------------------------------------
    # CUSTOMER DASHBOARD
    # -----------------------------------------------------

    elif user.role == User.Role.CUSTOMER:
        customer_orders = Order.objects.filter(customer=user)
        customer_deliveries = Delivery.objects.filter(
            order__customer=user
        ).select_related(
            "order", "order__vendor", "rider"
        )

        paid_orders = customer_orders.filter(
            payment_status=Order.PaymentStatus.PAID
        )

        context.update({
            "total_orders": customer_orders.count(),
            "pending_orders": customer_orders.filter(
                status=Order.Status.PENDING
            ).count(),
            "completed_orders": customer_orders.filter(
                status=Order.Status.COMPLETED
            ).count(),
            "cancelled_orders": customer_orders.filter(
                status=Order.Status.CANCELLED
            ).count(),
            "paid_orders": paid_orders.count(),
            "total_spent": paid_orders.aggregate(
                total=Sum("total_amount")
            )["total"] or 0,
            "total_deliveries": customer_deliveries.count(),
            "recent_orders": customer_orders.select_related(
                "vendor"
            ).order_by("-created_at")[:10],
            "recent_deliveries": customer_deliveries.order_by(
                "-created_at"
            )[:10],
        })

    # -----------------------------------------------------
    # VENDOR DASHBOARD
    # -----------------------------------------------------

    elif user.role == User.Role.VENDOR:
        vendor = getattr(user, "vendor", None)

        if not vendor:
            messages.error(
                request,
                "Your vendor profile could not be found. Please contact support."
            )
            return redirect("accounts:profile")

        if vendor.status != Vendor.Status.APPROVED:
            messages.warning(
                request,
                "Your vendor application must be approved before accessing the vendor dashboard."
            )
            return redirect("vendors:profile")

        vendor_products = Product.objects.filter(vendor=vendor)
        vendor_orders = Order.objects.filter(vendor=vendor)
        vendor_paid_orders = vendor_orders.filter(
            payment_status=Order.PaymentStatus.PAID
        )

        context.update({
            "vendor": vendor,

            "total_products": vendor_products.count(),
            "available_products": vendor_products.filter(
                is_available=True
            ).count(),
            "out_of_stock_products": vendor_products.filter(
                stock_quantity=0
            ).count(),

            "total_orders": vendor_orders.count(),
            "pending_orders": vendor_orders.filter(
                status=Order.Status.PENDING
            ).count(),
            "processing_orders": vendor_orders.filter(
                status=Order.Status.PROCESSING
            ).count(),
            "completed_orders": vendor_orders.filter(
                status=Order.Status.COMPLETED
            ).count(),
            "cancelled_orders": vendor_orders.filter(
                status=Order.Status.CANCELLED
            ).count(),

            "paid_orders": vendor_paid_orders.count(),
            "total_revenue": vendor_paid_orders.aggregate(
                total=Sum("total_amount")
            )["total"] or 0,

            "recent_products": vendor_products.order_by("-id")[:10],
            "recent_orders": vendor_orders.select_related(
                "customer"
            ).order_by("-created_at")[:10],
        })

    # -----------------------------------------------------
    # RIDER DASHBOARD
    # -----------------------------------------------------

    elif user.role == User.Role.RIDER:
        # Do not filter by delivery status here. The rider must be
        # able to see every delivery linked to their account, including
        # pending deliveries that still need payment/preparation attention.
        rider_deliveries = Delivery.objects.filter(
            rider_id=user.pk
        ).select_related(
            "order",
            "order__customer",
            "order__vendor",
            "rider",
        ).order_by("-created_at")

        assigned_deliveries = rider_deliveries.filter(
            status=Delivery.Status.ASSIGNED
        )
        picked_up_deliveries = rider_deliveries.filter(
            status=Delivery.Status.PICKED_UP
        )
        in_transit_deliveries = rider_deliveries.filter(
            status=Delivery.Status.IN_TRANSIT
        )
        completed_deliveries = rider_deliveries.filter(
            status=Delivery.Status.DELIVERED
        )
        failed_deliveries = rider_deliveries.filter(
            status=Delivery.Status.FAILED
        )
        pending_deliveries = rider_deliveries.filter(
            status=Delivery.Status.PENDING
        )

        # A pending delivery may still be awaiting payment. Keep it
        # visible, but do not treat it as ready for collection.
        awaiting_payment_deliveries = rider_deliveries.filter(
            order__payment_status__in=[
                Order.PaymentStatus.UNPAID,
                Order.PaymentStatus.PENDING,
            ]
        )

        context.update({
            "rider": user,

            # Overall workload
            "total_deliveries": rider_deliveries.count(),
            "pending_deliveries": pending_deliveries.count(),
            "assigned_deliveries_count": assigned_deliveries.count(),
            "picked_up_deliveries": picked_up_deliveries.count(),
            "in_transit_deliveries": in_transit_deliveries.count(),
            "completed_deliveries": completed_deliveries.count(),
            "failed_deliveries": failed_deliveries.count(),

            # Extra operational information
            "awaiting_payment_deliveries": awaiting_payment_deliveries.count(),
            "ready_for_pickup_deliveries": assigned_deliveries.count(),
            "active_deliveries": (
                assigned_deliveries.count()
                + picked_up_deliveries.count()
                + in_transit_deliveries.count()
            ),

            # Separate querysets for dashboard sections
            "assigned_deliveries": assigned_deliveries.select_related(
                "order", "order__customer", "order__vendor"
            ),
            "pending_delivery_list": pending_deliveries.select_related(
                "order", "order__customer", "order__vendor"
            ),
            "active_delivery_list": rider_deliveries.filter(
                status__in=[
                    Delivery.Status.ASSIGNED,
                    Delivery.Status.PICKED_UP,
                    Delivery.Status.IN_TRANSIT,
                ]
            ).select_related(
                "order", "order__customer", "order__vendor"
            ),
            "recent_deliveries": rider_deliveries[:10],
        })

    return render(request, "dashboard.html", context)


# =========================================================
# USER PROFILE
# =========================================================

@login_required
def profile_view(request):
    return render(request, "profile.html", {"user": request.user})


# =========================================================
# EDIT PROFILE
# =========================================================

@login_required
def edit_profile_view(request):
    if request.method == "POST":
        form = ProfileUpdateForm(
            request.POST,
            instance=request.user
        )

        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Your profile has been updated successfully."
            )
            return redirect("accounts:profile")
    else:
        form = ProfileUpdateForm(instance=request.user)

    return render(request, "edit_profile.html", {"form": form})


# =========================================================
# LOGOUT
# =========================================================

@require_POST
@login_required
def logout_view(request):
    logout(request)
    messages.success(request, "You have logged out successfully.")
    return redirect("accounts:login")
