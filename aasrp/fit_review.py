"""Compare a killmail with one doctrine fit and quote the eligible replacement parts."""

# Standard Library
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal

# Third Party
from eve_sde.models import ItemType

# Django
from django.apps import apps
from django.utils.translation import gettext_lazy as _

# AA SRP
from aasrp.integrations import (
    can_use_fittings,
    doctrine_for_link,
    fits_for,
    staging_for_link,
)

# EVE inventory flags, expressed as the first flag in each rack.
RACKS = {
    "HiSlot": (27, _("High")),
    "MedSlot": (19, _("Mid")),
    "LoSlot": (11, _("Low")),
    "RigSlot": (92, _("Rig")),
    "SubSystemSlot": (125, _("Subsystem")),
}
FLAGS = {
    flag: rack
    for rack, (first, _) in RACKS.items()
    for n in range(8)
    for flag in (first + n, f"{rack}{n}")
}


def extract_equipment(items):
    """Keep only top-level fitted items. Never traverse container or module contents."""
    if not isinstance(items, list):
        return None
    quantities = Counter()
    for item in items:
        if not isinstance(item, dict):
            return None
        flag = item.get("flag")
        if not isinstance(flag, (int, str)):
            return None
        rack = FLAGS.get(flag)
        if not rack:
            continue
        type_id = item.get("item_type_id")
        counts = [
            item.get(field) or 0 for field in ("quantity_destroyed", "quantity_dropped")
        ]
        if (
            not isinstance(type_id, int)
            or type_id <= 0
            or any(not isinstance(n, int) or n < 0 for n in counts)
            or not sum(counts)
        ):
            return None
        quantities[rack, type_id] += sum(counts)
    return [
        {"rack": rack, "type_id": type_id, "quantity": quantity}
        for (rack, type_id), quantity in sorted(quantities.items())
    ]


def _fit_items(fit):
    quantities = Counter()
    for item in fit.items.all():
        rack = FLAGS.get(item.flag)
        if rack and item.quantity > 0:
            quantities[rack, item.type_fk_id] += item.quantity
    return quantities


def compare(expected, actual):
    """Each rack/type pair has its own cap. Never combine two fit variants."""
    rows = []
    for rack, type_id in sorted(
        expected.keys() | actual.keys(),
        key=lambda key: (list(RACKS).index(key[0]), key[1]),
    ):
        need = expected[rack, type_id]
        lost = actual[rack, type_id]
        if need == lost:
            status = _("Match")
        elif not need:
            status = _("Wrong module")
        elif not lost:
            status = _("Missing")
        elif lost > need:
            status = _("Extra")
        else:
            status = _("Too few")
        rows.append(
            {
                "rack": RACKS[rack][1],
                "type_id": type_id,
                "expected": need,
                "actual": lost,
                "eligible": min(need, lost),
                "different": need != lost,
                "status": status,
            }
        )
    return rows


def quote(rows, orders):
    """Fill the hull and each eligible quantity from cheapest sell orders first."""
    remaining = {}
    for type_id, volume, price in orders:
        remaining.setdefault(type_id, []).append([volume, Decimal(str(price))])
    for row in rows:
        wanted = row["eligible"]
        if not wanted:
            continue
        cost = Decimal(0)
        for tier in remaining.get(row["type_id"], []):
            take = min(wanted, tier[0])
            cost += take * tier[1]
            tier[0] -= take
            wanted -= take
            if not wanted:
                break
        row["short"] = wanted
        if not wanted:
            row["cost"] = cost


def _price_review(review, claim, location):
    rows = review["rows"]
    hull = {"type_id": claim.ship_id, "eligible": 1}
    parts = [hull, *rows]
    type_ids = {row["type_id"] for row in parts if row["eligible"]}
    orders = (
        apps.get_model("markettracker", "MarketOrderSnapshot")
        .objects.filter(
            tracked_item__location=location,
            structure_id=location.location_id,
            tracked_item__item_id__in=type_ids,
            is_buy_order=False,
            price__gt=0,
            volume_remain__gt=0,
        )
        .order_by("price", "order_id")
        .values_list("tracked_item__item_id", "volume_remain", "price")
    )
    quote(parts, orders)
    review.update(location=location, hull=hull)
    platinum = next(
        (
            level
            for level in claim.insurance.all()
            if level.insurance_level.casefold() == "platinum"
        ),
        None,
    )
    if platinum:
        review["platinum"] = platinum
        review["deduction"] = Decimal(str(platinum.insurance_payout)) - Decimal(
            str(platinum.insurance_cost)
        )
    missing = [part for part in parts if part.get("short")]
    if missing:
        review["shortage"] = True
    else:
        fitted = sum((row.get("cost", 0) for row in rows), Decimal(0))
        review["fitted_total"] = fitted
        if platinum:
            net = hull["cost"] + fitted - review["deduction"]
            review["amount"] = max(
                0, int(net.quantize(Decimal(1), rounding=ROUND_HALF_UP))
            )


def build_review(claim, user, selected_fit=None):
    """Read the current fit, sell snapshot and saved insurance without changing a payout."""
    if not can_use_fittings(user):
        return None
    link = claim.srp_link
    doctrine = doctrine_for_link(user, link)
    if not doctrine:
        return {
            "error": _(
                "No accessible doctrine matched this link. Choose one in Edit SRP link."
            )
        }
    review = {"doctrine": doctrine}
    fits = list(fits_for(user, doctrine, claim.ship_id))
    if not fits:
        return dict(
            review,
            error=_("This hull has no fit in the linked doctrine. Review it manually."),
        )
    if claim.fitted_items is None:
        return dict(
            review,
            load_items=bool(claim.killmail_id),
            error=_("This request has no saved equipment list."),
        )

    actual = Counter(
        {
            (item["rack"], item["type_id"]): item["quantity"]
            for item in claim.fitted_items
        }
    )
    variants = [(fit, _fit_items(fit)) for fit in fits]
    ids = {tid for _, tid in actual}
    for _fit, expected in variants:
        ids.update(tid for _, tid in expected)
    types = {
        pk: (name, category)
        for pk, name, category in ItemType.objects.filter(pk__in=ids).values_list(
            "pk", "name", "group__category_id"
        )
    }
    # Charges can share the module's actual inventory flag, even outside nested items.
    excluded = {tid for tid, (_, category) in types.items() if category in (8, 18)}
    for quantities in [actual, *(items for _, items in variants)]:
        for key in list(quantities):
            if key[1] in excluded:
                del quantities[key]

    def distance(candidate):
        fit, expected = candidate
        missing, extra = (expected - actual).total(), (actual - expected).total()
        return missing + extra, -(expected & actual).total(), fit.pk

    variants.sort(key=distance)
    fit, expected = next(
        (pair for pair in variants if str(pair[0].pk) == selected_fit), variants[0]
    )
    rows = compare(expected, actual)
    for row in rows:
        row["name"] = types.get(row["type_id"], (None,))[0] or _("Type %(id)s") % {
            "id": row["type_id"]
        }
    review.update(
        fit=fit,
        fits=[pair[0] for pair in variants],
        rows=rows,
        differences=sum(row["different"] for row in rows),
    )
    if not apps.is_installed("markettracker") or not user.has_perm(
        "markettracker.basic_access"
    ):
        review["market_error"] = _("Staging prices require Market Tracker access.")
    elif location := staging_for_link(user, link):
        _price_review(review, claim, location)
    else:
        review["market_error"] = _(
            "Select an active staging structure in Edit SRP link."
        )
    return review


def load_equipment(claim):
    """Explicit, one-time retrieval for old requests. Do not recalculate the loss."""
    # AA SRP
    from aasrp.managers import SrpRequestManager
    from aasrp.providers.esi import ESIHandler, esi

    if claim.fitted_items is not None or not claim.killmail_id:
        return
    try:
        record = SrpRequestManager.get_zkillboard_data(str(claim.killmail_id))
        if (
            not isinstance(record, dict)
            or record.get("killmail_id") != claim.killmail_id
        ):
            return
        victim = record.get("victim", {})
        if not isinstance(victim, dict) or victim.get("items") is None:
            result = ESIHandler.result(
                operation=esi.client.Killmails.GetKillmailsKillmailIdKillmailHash(
                    killmail_id=claim.killmail_id,
                    killmail_hash=record["zkb"]["hash"],
                ),
                use_etag=False,
            )
            if result is None or result.killmail_id != claim.killmail_id:
                return
            victim = result.victim.model_dump()
        if victim.get("ship_type_id") != claim.ship_id or (
            claim.character_id
            and victim.get("character_id") != claim.character.character_id
        ):
            return
        equipment = extract_equipment(victim.get("items"))
    except (ValueError, KeyError, TypeError):
        return
    if equipment is not None:
        type(claim).objects.filter(pk=claim.pk, fitted_items__isnull=True).update(
            fitted_items=equipment
        )
        claim.refresh_from_db(fields=["fitted_items"])
