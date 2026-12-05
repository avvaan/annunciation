from modeltranslation.translator import TranslationOptions, register

from .models import Category, Product, ProductImage, ShopSettings


@register(ShopSettings)
class ShopSettingsTranslationOptions(TranslationOptions):
    fields = ("intro", "pickup_details")


@register(Category)
class CategoryTranslationOptions(TranslationOptions):
    fields = ("name",)


@register(Product)
class ProductTranslationOptions(TranslationOptions):
    fields = ("name", "author", "description", "seo_title", "seo_description", "seo_keywords")


@register(ProductImage)
class ProductImageTranslationOptions(TranslationOptions):
    fields = ("alt_text",)
