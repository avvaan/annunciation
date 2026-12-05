def visible_document_qs(qs, ministry, user):
    """Filter a MinistryDocument/MinistryReport queryset by visibility against user's tier.

    "all" means everyone signed in to the portal (as on St Nina's), not the
    anonymous public: a guest who is not signed in sees no files at all.
    """
    if not getattr(user, "is_authenticated", False):
        return qs.none()
    if ministry.is_leader(user):
        return qs
    if ministry.is_member(user):
        return qs.exclude(visibility="leaders")
    return qs.filter(visibility="all")


def is_any_ministry_leader(user):
    if not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True
    from .models import Ministry, MinistryMembership

    return Ministry.objects.filter(leaders=user).exists() or MinistryMembership.objects.filter(
        user=user, role=MinistryMembership.Role.LEADER, status=MinistryMembership.Status.ACTIVE
    ).exists()


def can_approve_accounts(user):
    """Staff, council members or any ministry leader may approve sign-ups.

    The same rule as ``council.access.can_approve_accounts``; kept here so the
    ministries app does not depend on the council for its own pages.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    from .models import _is_council_member

    return user.is_staff or _is_council_member(user) or is_any_ministry_leader(user)


def account_approver_required(view_func):
    from functools import wraps

    from django.contrib.auth.views import redirect_to_login
    from django.shortcuts import redirect

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not can_approve_accounts(request.user):
            return redirect("ministries:dashboard")
        return view_func(request, *args, **kwargs)

    return _wrapped


def visible_ministries(user):
    """Active ministries whose content this user may see (closed ones need membership)."""
    from .models import Ministry

    return [m for m in Ministry.objects.filter(is_active=True).prefetch_related("leaders")
            if not m.is_private or m.is_member(user)]
