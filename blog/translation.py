from modeltranslation.translator import TranslationOptions, register

from .models import BlogPost


@register(BlogPost)
class BlogPostTranslationOptions(TranslationOptions):
    # Russian is the source (MODELTRANSLATION_DEFAULT_LANGUAGE); an empty
    # English field falls back to it.
    fields = ("title", "excerpt", "html_content")
