"""Entry point for enquiries about baptism, for whichever app owns the form.

The public "how to become Orthodox" / newcomer form belongs to another area of
the site. It hands an enquiry over with :func:`record_inquiry`; the catechists
then see it on their ministry page, contact the person and receive them as a
catechumen.
"""

from .models import Inquirer, catechesis_ministry


def record_inquiry(name, phone="", email="", address="", age=None, message=""):
    """Create an ``Inquirer`` for the catechism ministry and return it.

    The ministry is resolved the way the portal detects it (the
    ``tracks_catechumens`` switch or a name with «катех»/«оглаш»); when none
    exists yet the enquiry is kept without one and shows up on the first
    catechism ministry page, so nothing sits unseen in the admin.
    """
    return Inquirer.objects.create(
        ministry=catechesis_ministry(),
        name=(name or "").strip()[:200],
        phone=(phone or "").strip()[:30],
        email=(email or "").strip(),
        address=(address or "").strip()[:300],
        age=age or None,
        message=(message or "").strip(),
    )
