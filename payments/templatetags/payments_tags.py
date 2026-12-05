"""``{% online_giving %}`` — the parish donation page's online cards.

The donation page belongs to ``core`` (DonationPage / DonationMethod, the
Realm links). This tag adds, as cards in the same list, the online card form
(only while Square is configured) and the yearly pledge (only while the
office accepts pledges), so core needs two lines and no view change.
"""
from django import template

from .. import square
from ..models import PaymentSettings

register = template.Library()


@register.inclusion_tag("payments/_online_giving.html")
def online_giving():
    return {
        "square_enabled": square.card_form_enabled(),
        "pledges_open": PaymentSettings.get_solo().pledges_open,
    }
