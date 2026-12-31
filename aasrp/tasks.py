"""Background equipment retrieval and comparison warm-up for pending requests."""

# Standard Library
import logging

# Third Party
from celery import shared_task

# Django
from django.apps import apps
from django.core.cache import cache

# AA SRP
from aasrp.fit_review import load_equipment, prepare_comparisons
from aasrp.models import SrpRequest

logger = logging.getLogger(__name__)


def _key(link_id, claim_id):
    return f"aasrp:checking:{link_id}:{claim_id}"


def queue_checks(link_id, ids):
    """Stagger legacy killmail lookups. A repeated click must not duplicate work."""
    if not apps.is_installed("fittings"):
        return 0
    count = 0
    for claim_id in ids:
        key = _key(link_id, claim_id)
        delay = count * 2
        if not cache.add(key, 1, timeout=delay + 600):
            continue
        try:
            check_fit.apply_async(args=(link_id, claim_id), countdown=delay)
        except Exception:
            cache.delete(key)
            raise
        count += 1
    return count


def pending_checks(link_id, ids):
    keys = [_key(link_id, pk) for pk in ids]
    return len(cache.get_many(keys)) if keys else 0


@shared_task(ignore_result=True)
def check_fit(link_id, claim_id):
    """Only numeric intersections are cached. Reviewers' access is checked on display."""
    try:
        if not apps.is_installed("fittings"):
            return
        claim = (
            SrpRequest.objects.select_related("character")
            .filter(
                pk=claim_id,
                srp_link_id=link_id,
                request_status=SrpRequest.Status.PENDING,
            )
            .first()
        )
        if not claim:
            return
        if claim.fitted_items is None:
            load_equipment(claim)
        if claim.fitted_items is not None:
            fits = (
                apps.get_model("fittings", "Fitting")
                .objects.filter(ship_type_id=claim.ship_id, doctrines__isnull=False)
                .distinct()
                .prefetch_related("items")
            )
            prepare_comparisons([claim], list(fits))
        else:
            logger.warning("Could not verify equipment for SRP request %s", claim_id)
    finally:
        cache.delete(_key(link_id, claim_id))
