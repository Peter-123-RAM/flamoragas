
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

User = get_user_model()


class CheckoutForm(forms.Form):

    # ==================================================
    # RECIPIENT INFORMATION
    # ==================================================

    recipient_name = forms.CharField(
        max_length=150,
        label="Recipient's Full Name",
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Enter recipient name',
            'autocomplete': 'name',
        })
    )

    delivery_phone = forms.CharField(
        max_length=20,
        label='Delivery Phone Number',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 0712345678',
            'autocomplete': 'tel',
        })
    )

    # ==================================================
    # DELIVERY ADDRESS
    # ==================================================

    delivery_address = forms.CharField(
        max_length=255,
        label='Delivery Address',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Estate, building, street or landmark',
            'autocomplete': 'street-address',
        })
    )

    delivery_town = forms.CharField(
        max_length=100,
        initial='Kisii',
        label='Town',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Enter your town',
            'autocomplete': 'address-level2',
        })
    )

    delivery_notes = forms.CharField(
        required=False,
        label='Additional Delivery Instructions',
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 3,
            'placeholder': (
                'Optional instructions, such as nearby landmarks '
                'or directions to your location.'
            ),
        })
    )

    # ==================================================
    # DELIVERY METHOD
    # ==================================================

    delivery_method = forms.ChoiceField(
        choices=[
            ('RIDER', 'Delivery by a GASLINK delivery rider'),
            ('VENDOR', 'Delivery directly by the vendor'),
        ],
        initial='RIDER',
        label='Preferred Delivery Method',
        widget=forms.Select(attrs={
            'class': 'form-control',
            'id': 'id_delivery_method',
        })
    )

    # ==================================================
    # CUSTOMER GPS LOCATION
    # ==================================================

    delivery_latitude = forms.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        label='Delivery Latitude',
        widget=forms.HiddenInput(attrs={
            'id': 'id_delivery_latitude',
        })
    )

    delivery_longitude = forms.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        label='Delivery Longitude',
        widget=forms.HiddenInput(attrs={
            'id': 'id_delivery_longitude',
        })
    )

    # ==================================================
    # INITIALIZE CHECKOUT FORM
    # ==================================================

    def __init__(self, *args, vendor_groups=None, **kwargs):

        super().__init__(*args, **kwargs)

        self.vendor_groups = vendor_groups or {}

        self.rider_field_names = {}

        self.vendors = self._get_vendors(self.vendor_groups)

        # Only active GASLINK riders are eligible.
        active_riders = User.objects.filter(
            role='RIDER',
            is_active=True
        ).order_by(
            'first_name',
            'last_name',
            'username'
        )

        # Create one independent rider field for each vendor.
        for vendor in self.vendors:

            field_name = f'rider_for_vendor_{vendor.pk}'

            self.rider_field_names[vendor.pk] = field_name

            self.fields[field_name] = forms.ModelChoiceField(
                queryset=active_riders,
                required=False,
                empty_label='Select a delivery rider',
                label=f'GASLINK Rider for {vendor.business_name}',
                help_text=(
                    f'Select the active GASLINK rider who will '
                    f'collect the order from {vendor.business_name} '
                    f'and deliver it to the customer.'
                ),
                widget=forms.Select(attrs={
                    'class': 'form-control',
                    'data-rider-field': 'true',
                })
            )

    # ==================================================
    # NORMALIZE VENDOR GROUPS
    # ==================================================

    @staticmethod
    def _get_vendors(vendor_groups):
        """
        Supports:

        1. A dictionary keyed by vendor objects.
        2. A dictionary containing vendor objects as values.
        3. A list or queryset of vendor objects.

        Removes duplicates while preserving order.
        """

        vendors = []

        if isinstance(vendor_groups, dict):

            for key, value in vendor_groups.items():

                # Normal checkout structure:
                # {vendor_object: [cart_items]}
                if (
                    hasattr(key, 'pk')
                    and hasattr(key, 'business_name')
                ):
                    vendors.append(key)

                # Alternative structure:
                # {some_key: vendor_object}
                elif (
                    hasattr(value, 'pk')
                    and hasattr(value, 'business_name')
                ):
                    vendors.append(value)

        elif vendor_groups is not None:

            vendors = list(vendor_groups)

        unique_vendors = []

        seen_ids = set()

        for vendor in vendors:

            if not (
                hasattr(vendor, 'pk')
                and hasattr(vendor, 'business_name')
            ):
                continue

            if vendor.pk is None:
                continue

            if vendor.pk in seen_ids:
                continue

            seen_ids.add(vendor.pk)

            unique_vendors.append(vendor)

        return unique_vendors

    # ==================================================
    # VALIDATE RECIPIENT NAME
    # ==================================================

    def clean_recipient_name(self):

        name = self.cleaned_data.get(
            'recipient_name', ''
        ).strip()

        if not name:
            raise forms.ValidationError(
                'Please enter the recipient name.'
            )

        return name

    # ==================================================
    # VALIDATE DELIVERY PHONE
    # ==================================================

    def clean_delivery_phone(self):

        phone = self.cleaned_data.get(
            'delivery_phone', ''
        ).strip()

        normalized_phone = (
            phone.replace(' ', '')
            .replace('-', '')
            .replace('(', '')
            .replace(')', '')
        )

        if normalized_phone.startswith('+'):
            normalized_phone = normalized_phone[1:]

        if not normalized_phone.isdigit():
            raise forms.ValidationError(
                'Enter a valid phone number.'
            )

        # Convert 07XXXXXXXX or 01XXXXXXXX
        # into 254XXXXXXXXX.
        if (
            len(normalized_phone) == 10
            and normalized_phone.startswith(('07', '01'))
        ):
            normalized_phone = '254' + normalized_phone[1:]

        # Convert 7XXXXXXXX or 1XXXXXXXX
        # into 254XXXXXXXXX.
        elif (
            len(normalized_phone) == 9
            and normalized_phone.startswith(('7', '1'))
        ):
            normalized_phone = '254' + normalized_phone

        # Validate normalized Kenyan phone number.
        if (
            len(normalized_phone) != 12
            or not normalized_phone.startswith('254')
            or normalized_phone[3] not in ('1', '7')
        ):
            raise forms.ValidationError(
                'Enter a valid Kenyan phone number, '
                'for example 0712345678 or 254712345678.'
            )

        return normalized_phone

    # ==================================================
    # VALIDATE DELIVERY ADDRESS
    # ==================================================

    def clean_delivery_address(self):

        address = self.cleaned_data.get(
            'delivery_address', ''
        ).strip()

        if not address:
            raise forms.ValidationError(
                'Please enter your delivery address.'
            )

        return address

    # ==================================================
    # VALIDATE DELIVERY TOWN
    # ==================================================

    def clean_delivery_town(self):

        town = self.cleaned_data.get(
            'delivery_town', ''
        ).strip()

        if not town:
            raise forms.ValidationError(
                'Please enter your delivery town.'
            )

        return town

    # ==================================================
    # VALIDATE DELIVERY NOTES
    # ==================================================

    def clean_delivery_notes(self):

        notes = self.cleaned_data.get(
            'delivery_notes', ''
        ).strip()

        return notes

    # ==================================================
    # VALIDATE GPS LATITUDE
    # ==================================================

    def clean_delivery_latitude(self):

        latitude = self.cleaned_data.get(
            'delivery_latitude'
        )

        if latitude is not None:

            if (
                latitude < Decimal('-90')
                or latitude > Decimal('90')
            ):
                raise forms.ValidationError(
                    'Invalid GPS latitude.'
                )

        return latitude

    # ==================================================
    # VALIDATE GPS LONGITUDE
    # ==================================================

    def clean_delivery_longitude(self):

        longitude = self.cleaned_data.get(
            'delivery_longitude'
        )

        if longitude is not None:

            if (
                longitude < Decimal('-180')
                or longitude > Decimal('180')
            ):
                raise forms.ValidationError(
                    'Invalid GPS longitude.'
                )

        return longitude

    # ==================================================
    # VALIDATE COMPLETE CHECKOUT
    # ==================================================

    def clean(self):

        cleaned_data = super().clean()

        latitude = cleaned_data.get(
            'delivery_latitude'
        )

        longitude = cleaned_data.get(
            'delivery_longitude'
        )

        # Both GPS coordinates must be provided together.
        if (latitude is None) != (longitude is None):

            raise forms.ValidationError(
                'Both GPS coordinates must be provided together.'
            )

        delivery_method = cleaned_data.get(
            'delivery_method'
        )

        # ==================================================
        # RIDER DELIVERY VALIDATION
        # ==================================================

        if delivery_method == 'RIDER':

            for vendor in self.vendors:

                field_name = self.rider_field_names.get(
                    vendor.pk
                )

                if not field_name:
                    continue

                selected_rider = cleaned_data.get(
                    field_name
                )

                if selected_rider is None:

                    self.add_error(
                        field_name,
                        (
                            f'Please select an active GASLINK rider '
                            f'for {vendor.business_name}.'
                        )
                    )

                    continue

                # Verify the selected account again against
                # the database, rather than trusting submitted data.
                rider_is_valid = User.objects.filter(
                    pk=selected_rider.pk,
                    role='RIDER',
                    is_active=True
                ).exists()

                if not rider_is_valid:

                    self.add_error(
                        field_name,
                        (
                            'The selected account is not an active '
                            'GASLINK delivery rider. Please select '
                            'another rider.'
                        )
                    )

        return cleaned_data
