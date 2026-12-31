"""Access to optional AA applications. No cross-app foreign keys or startup imports."""

# Standard Library
from decimal import Decimal, InvalidOperation

# Third Party
from requests import RequestException

# Django
from django.apps import apps
from django.db.models import Prefetch, Q


def can_use_fittings(user):
    return apps.is_installed("fittings") and user.has_perm("fittings.access_fittings")


def doctrines_for(user):
    """Match Fittings' doctrine category visibility, including uncategorised doctrines."""
    if not can_use_fittings(user):
        return None
    doctrines = apps.get_model("fittings", "Doctrine").objects.all()
    if not user.has_perm("fittings.manage"):
        doctrines = doctrines.filter(
            Q(category__groups__isnull=True) | Q(category__groups__in=user.groups.all())
        ).distinct()
    return doctrines.order_by("name", "pk")


def doctrine_for_link(user, link):
    doctrines = doctrines_for(user)
    if doctrines is None:
        return None
    if link.fittings_doctrine_id:
        return doctrines.filter(pk=link.fittings_doctrine_id).first()
    # Existing links have a free text label. Never pick an arbitrary duplicate.
    matches = list(doctrines.filter(name__iexact=link.fleet_doctrine.strip())[:2])
    return matches[0] if len(matches) == 1 else None


def candidate_fits(user, doctrines, ship_ids):
    """Fetch each fit once, with only the allowed doctrine memberships attached."""
    fits = apps.get_model("fittings", "Fitting").objects.filter(
        ship_type_id__in=ship_ids, doctrines__in=doctrines
    )
    if not user.has_perm("fittings.manage"):
        categories = apps.get_model("fittings", "Category").objects.filter(
            Q(groups__isnull=True) | Q(groups__in=user.groups.all())
        )
        # An uncategorised doctrine may still include a group-restricted fit.
        public = fits.exclude(
            Q(category__groups__isnull=False)
            | Q(doctrines__category__groups__isnull=False)
        )
        fits = fits.filter(
            Q(pk__in=public)
            | Q(category__in=categories)
            | Q(doctrines__category__in=categories)
        ).distinct()
    return (
        fits.distinct()
        .prefetch_related(
            "items",
            Prefetch("doctrines", queryset=doctrines, to_attr="visible_doctrines"),
        )
        .order_by("pk")
    )


def fits_for(user, doctrine, ship_id):
    return candidate_fits(user, doctrines_for(user).filter(pk=doctrine.pk), [ship_id])


def can_use_market(user):
    return apps.is_installed("markettracker") and user.has_perm(
        "markettracker.basic_access"
    )


def jita_sell_prices(type_ids):
    """Use Market Tracker's shared Janice batch and cache, including untracked types."""
    if not type_ids:
        return {}, set()
    try:
        # Older Market Tracker releases do not provide the Janice integration.
        # Third Party
        from markettracker.janice import get_jita_prices
    except ImportError:
        return {}, set()
    try:
        quotes = get_jita_prices(sorted(type_ids))
    except (RequestException, ValueError):
        return {}, set()

    prices = {}
    stale = set()
    for type_id in type_ids:
        entry = quotes.get(type_id) if isinstance(quotes, dict) else None
        if not isinstance(entry, dict):
            continue
        if entry.get("stale"):
            stale.add(type_id)
            continue
        try:
            price = Decimal(str(entry.get("price")))
        except InvalidOperation:
            continue
        if price.is_finite() and price > 0:
            prices[type_id] = price
    return prices, stale


def staging_locations(user):
    if not can_use_market(user):
        return None
    return (
        apps.get_model("markettracker", "TrackedLocation")
        .objects.filter(is_active=True, scope="structure")
        .order_by("-is_default", "name", "pk")
    )


def staging_for_link(user, link):
    locations = staging_locations(user)
    if locations is None:
        return None
    if link.staging_location_id:
        return locations.filter(pk=link.staging_location_id).first()
    choices = list(locations[:2])
    if len(choices) == 1 or (
        choices and choices[0].is_default and not choices[1].is_default
    ):
        return choices[0]
    return None
