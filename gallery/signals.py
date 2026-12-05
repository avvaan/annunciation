from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Video


@receiver(post_delete, sender=Video)
def _remove_stream_copy(sender, instance, **kwargs):
    """Don't orphan the transcoded copy in the Bunny library when the row goes.

    A signal rather than St Nina's `Video.delete()` override: the admin's
    "delete selected" action deletes a queryset, which never calls the
    model's own delete() but does send post_delete for every row.
    """
    if instance.bunny_video_guid:
        from . import bunny_stream
        bunny_stream.delete_video(instance.bunny_video_guid)
