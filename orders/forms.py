
from django import forms
from decimal import Decimal
from django.contrib.auth import get_user_model


User = get_user_model()


class CheckoutForm(forms.Form):

    # --------------------------------------------------
    # RECIPIENT INFORMATION
    # --------------------------------------------------

    recipient_name = forms.CharField(
        max_length=150,
        label="Recipient's Full Name",
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Enter recipient name',
            'autocomplete': 'name'
        })
    )

    delivery_phone = forms.CharField(
        max_length=20,
        label='Delivery Phone Number',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 0712345678',
            'autocomplete': 'tel'
        })
    )

    # --------------------------------------------------
    # DELIVERY ADDRESS
    # --------------------------------------------------

    delivery_address = forms.CharField(
        max_length=255,
        label='Delivery Address',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Estate, building, street or landmark',
            'autocomplete': 'street-address'
        })
    )

    delivery_town = forms.CharField(
        max_length=100,
        initial='Kisii',
        label='Town',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Enter your town',
            'autocomplete': 'address-level2'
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
            )
        })
    )

    # --------------------------------------------------
    # DELIVERY METHOD
    # --------------------------------------------------

    delivery_method = forms.ChoiceField(
        choices=[
            ('RIDER', 'Delivery by a GASLINK delivery rider'),
            ('VENDOR', 'Delivery directly by the vendor'),
        ],
        initial='RIDER',
        label='Preferred Delivery Method',
        widget=forms.Select(attrs={
            'class': 'form-control'
        })
    )

    # --------------------------------------------------
    # CUSTOMER GPS LOCATION
    # --------------------------------------------------

    delivery_latitude = forms.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        label='Delivery Latitude',
        widget=forms.HiddenInput()
    )

    delivery_longitude = forms.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        label='Delivery Longitude',
        widget=forms.HiddenInput()
    )

    # --------------------------------------------------
    # INITIALIZE DYNAMIC RIDER FIELDS
    # --------------------------------------------------

    def __init__(self, *args, vendor_groups=None, **kwargs):

        super().__init__(*args, **kwargs)

        self.vendor_groups = vendor_groups or {}
        self.rider_field_names = {}

        active_riders = User.objects.filter(
            role='RIDER',
            is_active=True
        ).order_by('first_name', 'last_name', 'username')

        for vendor in self.vendor_groups:

            field_name = f'rider_for_vendor_{vendor.pk}'

            self.rider_field_names[vendor.pk] = field_name

            self.fields[field_name] = forms.ModelChoiceField(
                queryset=active_riders,
                required=False,
                empty_label='Select a delivery rider',
                label=f'GASLINK Rider for {vendor.business_name}',
                help_text=(
                    'Choose the rider who will collect this order '
                    'from this vendor and deliver it to you.'
                ),
                widget=forms.Select(attrs={
                    'class': 'form-control'
                })
            )

    # --------------------------------------------------
    # VALIDATE RECIPIENT NAME
    # --------------------------------------------------

    def clean_recipient_name(self):

        name = self.cleaned_data['recipient_name'].strip()

        if not name:
            raise forms.ValidationError(
                'Please enter the recipient name.'
            )

        return name

    # --------------------------------------------------
    # VALIDATE DELIVERY PHONE
    # --------------------------------------------------

    def clean_delivery_phone(self):

        phone = self.cleaned_data['delivery_phone'].strip()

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

        if (
            len(normalized_phone) == 10
            and normalized_phone.startswith(('07', '01'))
        ):
            normalized_phone = '254' + normalized_phone[1:]

        elif (
            len(normalized_phone) == 9
            and normalized_phone.startswith(('7', '1'))
        ):
            normalized_phone = '254' + normalized_phone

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

    # --------------------------------------------------
    # VALIDATE DELIVERY ADDRESS
    # --------------------------------------------------

    def clean_delivery_address(self):

        address = self.cleaned_data['delivery_address'].strip()

        if not address:
            raise forms.ValidationError(
                'Please enter your delivery address.'
            )

        return address

    # --------------------------------------------------
    # VALIDATE DELIVERY TOWN
    # --------------------------------------------------

    def clean_delivery_town(self):

        town = self.cleaned_data['delivery_town'].strip()

        if not town:
            raise forms.ValidationError(
                'Please enter your delivery town.'
            )

        return town

    # --------------------------------------------------
    # VALIDATE GPS COORDINATES
    # --------------------------------------------------

    def clean_delivery_latitude(self):

        latitude = self.cleaned_data.get('delivery_latitude')

        if latitude is not None:

            if (
                latitude < Decimal('-90')
                or latitude > Decimal('90')
            ):
                raise forms.ValidationError(
                    'Invalid GPS latitude.'
                )

        return latitude

    def clean_delivery_longitude(self):

        longitude = self.cleaned_data.get('delivery_longitude')

        if longitude is not None:

            if (
                longitude < Decimal('-180')
                or longitude > Decimal('180')
            ):
                raise forms.ValidationError(
                    'Invalid GPS longitude.'
                )

        return longitude

    # --------------------------------------------------
    # VALIDATE COMPLETE CHECKOUT FORM
    # --------------------------------------------------

    def clean(self):

        cleaned_data = super().clean()

        latitude = cleaned_data.get('delivery_latitude')
        longitude = cleaned_data.get('delivery_longitude')

        if (latitude is None) != (longitude is None):

            raise forms.ValidationError(
                'Both GPS coordinates must be provided together.'
            )

        # Require one rider for every vendor order
        # when GASLINK rider delivery is selected.

        delivery_method = cleaned_data.get('delivery_method')

        if delivery_method == 'RIDER':

            for vendor_id, field_name in self.rider_field_names.items():

                selected_rider = cleaned_data.get(field_name)

                if not selected_rider:

                    vendor = next(
                        (
                            vendor
                            for vendor in self.vendor_groups
                            if vendor.pk == vendor_id
                        ),
                        None
                    )

                    vendor_name = (
                        vendor.business_name
                        if vendor
                        else 'this vendor'
                    )

                    self.add_error(
                        field_name,
                        f'Please select a GASLINK rider for {vendor_name}.'
                    )

        return cleaned_data
