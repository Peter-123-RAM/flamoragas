
from django import forms
from django.contrib.auth import get_user_model

from .models import Product, ProductCategory


User = get_user_model()


# ======================================================
# PRODUCT FORM
# ======================================================

class ProductForm(forms.ModelForm):

    class Meta:
        model = Product

        fields = [
            'name',
            'category',
            'product_type',
            'brand',
            'cylinder_size',
            'description',
            'price',
            'stock_quantity',
            'image',
            'preferred_rider',
            'is_available',
        ]

        widgets = {

            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter product name',
            }),

            'category': forms.Select(attrs={
                'class': 'form-control',
            }),

            'product_type': forms.Select(attrs={
                'class': 'form-control',
            }),

            'brand': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter brand name (optional)',
            }),

            'cylinder_size': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. 6 or 13',
                'step': '0.01',
                'min': '0.01',
            }),

            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 4,
                'placeholder': 'Describe the product',
            }),

            'price': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter price in KSh',
                'min': '0.01',
                'step': '0.01',
            }),

            'stock_quantity': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
            }),

            'image': forms.ClearableFileInput(attrs={
                'class': 'form-control',
            }),

            'preferred_rider': forms.Select(attrs={
                'class': 'form-control',
            }),

            'is_available': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }

    # ==================================================
    # INITIALIZE FORM
    # ==================================================

    def __init__(self, *args, **kwargs):

        # The vendor will be passed from products/views.py.
        self.vendor = kwargs.pop('vendor', None)

        super().__init__(*args, **kwargs)

        # ----------------------------------------------
        # PRODUCT CATEGORIES
        # ----------------------------------------------

        self.fields['category'].queryset = (
            ProductCategory.objects.all().order_by('name')
        )

        self.fields['category'].empty_label = (
            'Select a product category'
        )

        # ----------------------------------------------
        # AVAILABLE RIDERS
        # ----------------------------------------------

        self.fields['preferred_rider'].queryset = (
            User.objects.filter(
                role=User.Role.RIDER,
                is_active=True
            ).order_by(
                'first_name',
                'last_name',
                'username'
            )
        )

        self.fields['preferred_rider'].empty_label = (
            'Select a delivery rider'
        )

        self.fields['preferred_rider'].required = True

        self.fields['preferred_rider'].label = (
            'Preferred Delivery Rider'
        )

        self.fields['preferred_rider'].help_text = (
            'Select the rider who will normally deliver this product.'
        )

        # ----------------------------------------------
        # REQUIRED FIELDS
        # ----------------------------------------------

        self.fields['category'].required = True
        self.fields['name'].required = True
        self.fields['product_type'].required = True
        self.fields['price'].required = True
        self.fields['stock_quantity'].required = True

    # ==================================================
    # PRICE VALIDATION
    # ==================================================

    def clean_price(self):

        price = self.cleaned_data.get('price')

        if price is not None and price <= 0:

            raise forms.ValidationError(
                'Product price must be greater than zero.'
            )

        return price

    # ==================================================
    # CYLINDER SIZE VALIDATION
    # ==================================================

    def clean_cylinder_size(self):

        size = self.cleaned_data.get('cylinder_size')

        product_type = self.cleaned_data.get('product_type')

        if product_type in [
            Product.ProductType.REFILL,
            Product.ProductType.EXCHANGE,
            Product.ProductType.CYLINDER,
        ] and not size:

            raise forms.ValidationError(
                'Please specify the cylinder size in kilograms.'
            )

        if size is not None and size <= 0:

            raise forms.ValidationError(
                'Cylinder size must be greater than zero.'
            )

        return size

    # ==================================================
    # PREFERRED RIDER VALIDATION
    # ==================================================

    def clean_preferred_rider(self):

        rider = self.cleaned_data.get('preferred_rider')

        if rider is None:

            raise forms.ValidationError(
                'Please select a delivery rider.'
            )

        if rider.role != User.Role.RIDER:

            raise forms.ValidationError(
                'The selected account is not a registered rider.'
            )

        if not rider.is_active:

            raise forms.ValidationError(
                'The selected rider account is inactive.'
            )

        return rider

    # ==================================================
    # GENERAL PRODUCT VALIDATION
    # ==================================================

    def clean(self):

        cleaned_data = super().clean()

        stock = cleaned_data.get('stock_quantity')

        available = cleaned_data.get('is_available')

        if stock is not None and stock < 0:

            self.add_error(
                'stock_quantity',
                'Stock quantity cannot be negative.'
            )

        if stock == 0 and available:

            self.add_error(
                'stock_quantity',
                'A product with zero stock cannot be marked as available.'
            )

        return cleaned_data

    # ==================================================
    # SAVE PRODUCT
    # ==================================================

    def save(self, commit=True):

        product = super().save(commit=False)

        # Attach the logged-in vendor when creating a product.
        if self.vendor is not None and not product.pk:
            product.vendor = self.vendor

        if commit:
            product.save()
            self.save_m2m()

        return product
