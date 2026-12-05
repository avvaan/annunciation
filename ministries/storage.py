from core.storage import private_storage

# Ministry documents/reports/attachments live outside MEDIA_ROOT and are never
# served directly by the webserver — access goes through view functions that
# check MinistryDocument.visibility / membership before streaming the file.
#
# This used to be a plain FileSystemStorage(location=PRIVATE_MEDIA_ROOT),
# which froze the absolute path of the machine that ran makemigrations into
# the migration file. core.storage.PrivateMediaStorage reads the path from
# settings on every access and deconstructs to the bare class.
__all__ = ["private_storage"]
