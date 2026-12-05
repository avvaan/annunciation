from modeltranslation.translator import TranslationOptions, register

from .models import NewsPost


@register(NewsPost)
class NewsPostTranslationOptions(TranslationOptions):
    fields = ("title", "summary", "content", "author")
