from modeltranslation.translator import TranslationOptions, register

from .models import Album, Photo, Video, VideoCategory


@register(Album)
class AlbumTranslationOptions(TranslationOptions):
    fields = ("title", "description")


@register(Photo)
class PhotoTranslationOptions(TranslationOptions):
    fields = ("caption",)


@register(VideoCategory)
class VideoCategoryTranslationOptions(TranslationOptions):
    fields = ("title", "description")


@register(Video)
class VideoTranslationOptions(TranslationOptions):
    fields = ("title", "description")
