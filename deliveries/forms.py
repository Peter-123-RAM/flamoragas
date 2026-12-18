
from django import forms
from django.core.exceptions import ValidationError

from accounts.models import User
from .models import Delivery


# =====================================================
# RIDER ASSIGNMENT FORM
# =====================================================

class DeliveryAssignmentForm(forms.ModelForm):

    class Meta:
        model = Delivery

        fields = [
            'rider',
        ]

        widgets = {
            'rider': forms.Select(attrs={
                'class': 'form-control',
                'required': True,
            }),
        }

        labels = {
            'rider': 'Assign Delivery Rider',
        }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        # Only active registered riders can be selected.
        self.fields['rider'].queryset = User.objects.filter(
            role=User.Role.RIDER,
            is_active=True
        ).order_by('username')

        self.fields['rider'].empty_label = (
            'Select a delivery rider'
        )

        self.fields['rider'].required = True

        self.fields['rider'].help_text = (
            'Select an active rider who will deliver this order.'
        )

    def clean_rider(self):

        rider = self.cleaned_data.get('rider')

        if not rider:
            raise ValidationError(
                'Please select a delivery rider.'
            )

        if rider.role != User.Role.RIDER:
            raise ValidationError(
                'Only registered riders can be assigned deliveries.'
            )

        if not rider.is_active:
            raise ValidationError(
                'This rider account is currently inactive.'
            )

        return rider

    def clean(self):

        cleaned_data = super().clean()

        if not self.instance or not self.instance.pk:
            return cleaned_data

        if self.instance.status in [
            Delivery.Status.DELIVERED,
            Delivery.Status.FAILED,
            Delivery.Status.CANCELLED,
        ]:
            raise ValidationError(
                'Completed, failed or cancelled deliveries '
                'cannot be reassigned.'
            )

        if not self.instance.is_paid:
            raise ValidationError(
                'A rider cannot be assigned to an unpaid order.'
            )

        if not self.instance.is_rider_delivery:
            raise ValidationError(
                'This order must use Rider Delivery '
                'before a rider can be assigned.'
            )

        return cleaned_data


# =====================================================
# RIDER DELIVERY STATUS UPDATE FORM
# =====================================================

class DeliveryStatusUpdateForm(forms.ModelForm):

    class Meta:
        model = Delivery

        fields = [
            'status',
            'failure_reason',
        ]

        widgets = {
            'status': forms.Select(attrs={
                'class': 'form-control',
                'required': True,
            }),

            'failure_reason': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': (
                    'Explain why the delivery failed.'
                ),
            }),
        }

        labels = {
            'status': 'Update Delivery Status',
            'failure_reason': 'Reason for Failed Delivery',
        }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        # Riders can update delivery progress only.
        # They cannot assign riders or cancel deliveries.

        self.fields['status'].choices = [
            (
                Delivery.Status.PICKED_UP,
                'Picked Up'
            ),
            (
                Delivery.Status.IN_TRANSIT,
                'In Transit'
            ),
            (
                Delivery.Status.DELIVERED,
                'Delivered'
            ),
            (
                Delivery.Status.FAILED,
                'Failed'
            ),
        ]

        self.fields['status'].help_text = (
            'Update the current progress of this delivery.'
        )

        self.fields['failure_reason'].required = False

    def clean(self):

        cleaned_data = super().clean()

        new_status = cleaned_data.get('status')

        failure_reason = (
            cleaned_data.get('failure_reason') or ''
        ).strip()

        if new_status == Delivery.Status.FAILED:

            if not failure_reason:
                self.add_error(
                    'failure_reason',
                    'Please explain why the delivery failed.'
                )

        else:
            cleaned_data['failure_reason'] = ''

        if not self.instance or not self.instance.pk:
            return cleaned_data

        if not new_status:
            return cleaned_data

        current_status = self.instance.status

        # Define valid delivery progress transitions.
        allowed_transitions = {

            Delivery.Status.ASSIGNED: [
                Delivery.Status.PICKED_UP,
                Delivery.Status.FAILED,
            ],

            Delivery.Status.PICKED_UP: [
                Delivery.Status.IN_TRANSIT,
                Delivery.Status.FAILED,
            ],

            Delivery.Status.IN_TRANSIT: [
                Delivery.Status.DELIVERED,
                Delivery.Status.FAILED,
            ],

        }

        allowed_statuses = allowed_transitions.get(
            current_status,
            []
        )

        if new_status not in allowed_statuses:

            self.add_error(
                'status',
                'This delivery status change is not allowed.'
            )

        # Do not allow progress on unpaid orders.
        if not self.instance.is_paid:

            self.add_error(
                'status',
                'The order must be paid before delivery progress '
                'can be updated.'
            )

        # Ensure rider-delivery orders have an assigned rider.
        if (
            self.instance.is_rider_delivery
            and not self.instance.rider_id
        ):
            self.add_error(
                'status',
                'A rider must be assigned before delivery progress '
                'can be updated.'
            )

        return cleaned_data
