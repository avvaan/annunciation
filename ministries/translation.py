from modeltranslation.translator import TranslationOptions, register

from .models import CoffeeHourDuty, FastingWeekNote, Ministry


@register(Ministry)
class MinistryTranslationOptions(TranslationOptions):
    fields = ("name", "description", "announcement", "handout_intro")


@register(CoffeeHourDuty)
class CoffeeHourDutyTranslationOptions(TranslationOptions):
    fields = ("text",)


@register(FastingWeekNote)
class FastingWeekNoteTranslationOptions(TranslationOptions):
    fields = ("label", "note")
