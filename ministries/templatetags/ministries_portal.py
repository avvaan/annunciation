"""Small helpers for the ministries portal templates."""

from django import template

register = template.Library()


@register.filter
def can_approve_accounts(user):
    """Whether the portal menu should offer the sign-up approvals page."""
    from ministries.access import can_approve_accounts as allowed

    return allowed(user)


@register.filter
def person_name(user):
    """Full name, or the login when no name was given."""
    if not user:
        return ""
    return (user.get_full_name() or user.get_username()).strip()


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None
