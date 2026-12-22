
from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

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
                'maxlength': 200,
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
                'maxlength': 100,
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
                'step': '1',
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
    # INITIALIZATION
    # ==================================================

    def __init__(self, *args, **kwargs):

        # The authenticated vendor must be passed by the view
        # or trusted business-action handler.
        self.vendor = kwargs.pop('vendor', None)

        super().__init__(*args, **kwargs)

        # ----------------------------------------------
        # VENDOR OWNERSHIP PROTECTION
        # ----------------------------------------------

        if self.instance and self.instance.pk:

            if self.vendor is not None:

                if self.instance.vendor_id != self.vendor.pk:

                    raise ValidationError(
                        'You cannot edit a product belonging to another vendor.'
                    )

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

        self.fields['description'].required = True

        # ----------------------------------------------
        # PRODUCT IMAGE
        # ----------------------------------------------

        self.fields['image'].required = False

    # ==================================================
    # NAME VALIDATION
    # ==================================================

    def clean_name(self):

        name = self.cleaned_data.get('name')

        if not name:
            raise forms.ValidationError(
                'Please enter a product name.'
            )

        name = name.strip()

        if not name:
            raise forms.ValidationError(
                'Product name cannot be empty.'
            )

        return name

    # ==================================================
    # PRICE VALIDATION
    # ==================================================

    def clean_price(self):

        price = self.cleaned_data.get('price')

        if price is None or price <= 0:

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

        cylinder_products = [
            Product.ProductType.REFILL,
            Product.ProductType.EXCHANGE,
            Product.ProductType.CYLINDER,
        ]

        if product_type in cylinder_products and size is None:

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

        category = cleaned_data.get('category')

        product_type = cleaned_data.get('product_type')

        description = cleaned_data.get('description')

        # ----------------------------------------------
        # CATEGORY VALIDATION
        # ----------------------------------------------

        if category is None:

            self.add_error(
                'category',
                'Please select a product category.'
            )

        # ----------------------------------------------
        # PRODUCT TYPE VALIDATION
        # ----------------------------------------------

        valid_product_types = [
            choice[0]
            for choice in Product.ProductType.choices
        ]

        if (
            product_type
            and product_type not in valid_product_types
        ):

            self.add_error(
                'product_type',
                'Please select a valid product type.'
            )

        # ----------------------------------------------
        # DESCRIPTION VALIDATION
        # ----------------------------------------------

        if description is not None and not description.strip():

            self.add_error(
                'description',
                'Please provide a product description.'
            )

        # ----------------------------------------------
        # STOCK VALIDATION
        # ----------------------------------------------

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

        # ----------------------------------------------
        # VENDOR OWNERSHIP
        # ----------------------------------------------

        if not product.pk:

            if self.vendor is None:

                raise ValidationError(
                    'A verified vendor account is required to create a product.'
                )

            product.vendor = self.vendor

        else:

            if self.vendor is not None:

                if product.vendor_id != self.vendor.pk:

                    raise ValidationError(
                        'You cannot modify another vendor\'s product.'
                    )

        # ----------------------------------------------
        # MODEL VALIDATION
        # ----------------------------------------------

        product.full_clean()

        # ----------------------------------------------
        # SAVE PRODUCT
        # ----------------------------------------------

        if commit:

            product.save()

            self.save_m2m()

        return product
