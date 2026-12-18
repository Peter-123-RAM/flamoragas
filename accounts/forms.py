
from django import forms
from django.contrib.auth.forms import (
    UserCreationForm,
    AuthenticationForm,
)

from .models import User


# =========================================================
# CUSTOMER REGISTRATION FORM
# =========================================================

class RegisterForm(UserCreationForm):

    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={
            'placeholder': 'Enter your email address',
            'autocomplete': 'email',
        })
    )

    first_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter your first name',
            'autocomplete': 'given-name',
        })
    )

    last_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter your last name',
            'autocomplete': 'family-name',
        })
    )

    phone_number = forms.CharField(
        max_length=20,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter your phone number',
            'autocomplete': 'tel',
        })
    )

    class Meta:
        model = User

        fields = [
            'username',
            'first_name',
            'last_name',
            'email',
            'phone_number',
            'password1',
            'password2',
        ]

        widgets = {
            'username': forms.TextInput(attrs={
                'placeholder': 'Choose a username',
                'autocomplete': 'username',
            }),
        }

    def clean_email(self):

        email = self.cleaned_data['email'].strip().lower()

        if User.objects.filter(
            email__iexact=email
        ).exists():

            raise forms.ValidationError(
                'An account with this email address already exists.'
            )

        return email

    def clean_phone_number(self):

        phone = self.cleaned_data['phone_number'].strip()

        if not phone:
            raise forms.ValidationError(
                'Please enter your phone number.'
            )

        if len(phone) > 20:
            raise forms.ValidationError(
                'Phone number cannot exceed 20 characters.'
            )

        return phone

    def save(self, commit=True):

        user = super().save(commit=False)

        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        user.phone_number = self.cleaned_data['phone_number']

        # Public registration always creates a customer.
        user.role = User.Role.CUSTOMER

        if commit:
            user.save()
            self.save_m2m()

        return user


# =========================================================
# LOGIN FORM
# Supports username, email and vendor business name
# =========================================================

class LoginForm(AuthenticationForm):

    username = forms.CharField(
        label='Username, email or business name',
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter username, email or business name',
            'autofocus': True,
            'autocomplete': 'username',
        })
    )

    password = forms.CharField(
        label='Password',
        strip=False,
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Enter your password',
            'autocomplete': 'current-password',
        })
    )

    def clean(self):

        identifier = self.cleaned_data.get('username')
        password = self.cleaned_data.get('password')

        if identifier and password:

            identifier = identifier.strip()

            # ---------------------------------------------
            # SEARCH BY USERNAME
            # ---------------------------------------------

            user = User.objects.filter(
                username__iexact=identifier
            ).first()

            # ---------------------------------------------
            # SEARCH BY EMAIL
            # ---------------------------------------------

            if user is None:

                user = User.objects.filter(
                    email__iexact=identifier
                ).first()

            # ---------------------------------------------
            # SEARCH BY VENDOR BUSINESS NAME
            # ---------------------------------------------

            if user is None:

                from vendors.models import Vendor

                vendor = Vendor.objects.select_related(
                    'owner'
                ).filter(
                    business_name__iexact=identifier
                ).first()

                if vendor:
                    user = vendor.owner

            # AuthenticationForm uses the username field
            # to authenticate the identified account.
            if user is not None:

                self.cleaned_data['username'] = (
                    user.get_username()
                )

        return super().clean()


# =========================================================
# PROFILE UPDATE FORM
# =========================================================

class ProfileUpdateForm(forms.ModelForm):

    class Meta:

        model = User

        fields = [
            'first_name',
            'last_name',
            'email',
            'phone_number',
            'address',
            'city',
        ]

        widgets = {

            'first_name': forms.TextInput(attrs={
                'placeholder': 'Enter your first name',
                'autocomplete': 'given-name',
            }),

            'last_name': forms.TextInput(attrs={
                'placeholder': 'Enter your last name',
                'autocomplete': 'family-name',
            }),

            'email': forms.EmailInput(attrs={
                'placeholder': 'Enter your email address',
                'autocomplete': 'email',
            }),

            'phone_number': forms.TextInput(attrs={
                'placeholder': 'Enter your phone number',
                'autocomplete': 'tel',
            }),

            'address': forms.TextInput(attrs={
                'placeholder': 'Enter your address',
            }),

            'city': forms.TextInput(attrs={
                'placeholder': 'Enter your city',
            }),
        }

    def clean_email(self):

        email = self.cleaned_data['email'].strip().lower()

        existing_user = User.objects.filter(
            email__iexact=email
        ).exclude(
            pk=self.instance.pk
        ).exists()

        if existing_user:

            raise forms.ValidationError(
                'This email address is already being used by another account.'
            )

        return email

    def clean_phone_number(self):

        phone = self.cleaned_data['phone_number'].strip()

        if len(phone) > 20:

            raise forms.ValidationError(
                'Phone number cannot exceed 20 characters.'
            )

        return phone
