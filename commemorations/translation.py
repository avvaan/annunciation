from modeltranslation.translator import TranslationOptions, register

from .models import Offering


@register(Offering)
class OfferingTranslationOptions(TranslationOptions):
    # «Просфора» на русской странице и «Prosphora» на английской;
    # английское поле пустое — показывается русское.
    fields = ("title",)
