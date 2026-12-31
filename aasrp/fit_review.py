"""Compare a killmail with one doctrine fit and quote the eligible replacement parts."""

# Standard Library
import json
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from hashlib import sha256

# Third Party
from eve_sde.models import ItemType

# Django
from django.apps import apps
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import prefetch_related_objects
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# AA SRP
from aasrp.integrations import (
    can_use_fittings,
    can_use_market,
    candidate_fits,
    doctrine_for_link,
    doctrines_for,
    jita_sell_prices,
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
    """Consume each local tier once per claim, retaining any shortfall for Jita."""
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
        if wanted < row["eligible"]:
            row["staging_units"] = row["eligible"] - wanted
            row["staging_cost"] = cost
        if not wanted:
            row["cost"] = cost


def _price_reviews(link, user, ready):
    """Price a link's eligible losses with at most one lookup per market."""
    if not ready:
        return
    source = link.price_source
    modes = link.PriceSource
    location = None
    if source != modes.JITA:
        location = staging_for_link(user, link)
        if not location:
            for claim, review in ready:
                review["market_error"] = _(
                    "Select an active staging structure in Edit SRP link."
                )
            return

    parts_by_claim = {}
    for claim, review in ready:
        review["price_source"] = source
        if location:
            review["location"] = location
        review["hull"] = {"type_id": claim.ship_id, "eligible": 1}
        parts_by_claim[claim.pk] = [
            review["hull"],
            *(row for row in review["rows"] if row["eligible"]),
        ]
    ids = {p["type_id"] for parts in parts_by_claim.values() for p in parts}
    book = _order_book(location, ids) if location else {}
    missing = set()
    for parts in parts_by_claim.values():
        quote(
            parts,
            (
                tier
                for tid in {p["type_id"] for p in parts}
                for tier in book.get(tid, ())
            ),
        )
        missing.update(p["type_id"] for p in parts if p["short"])

    prices, stale = {}, set()
    if missing and source in (modes.JITA, modes.FALLBACK):
        prices, stale = jita_sell_prices(missing)
    for claim, review in ready:
        parts = parts_by_claim[claim.pk]
        for part in parts:
            units = part["short"]
            if not units:
                continue
            tid = part["type_id"]
            if tid in stale:
                part["jita_stale"] = review["jita_stale"] = True
            if tid in prices:
                cost = units * prices[tid]
                part.update(
                    jita_units=units,
                    jita_price=prices[tid],
                    jita_cost=cost,
                    cost=part.get("staging_cost", 0) + cost,
                    short=0,
                )
                review["used_jita"] = True
        _total_review(review, claim)


def _total_review(review, claim):
    rows = review["rows"]
    hull = review["hull"]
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
    review["shortage"] = bool(hull["short"] or any(row.get("short") for row in rows))
    if not any(row.get("short") for row in rows):
        fitted = sum((row.get("cost", 0) for row in rows), Decimal(0))
        review["fitted_total"] = fitted
        if platinum and not review["shortage"]:
            net = hull["cost"] + fitted - review["deduction"]
            review["amount"] = max(
                0, int(net.quantize(Decimal(1), rounding=ROUND_HALF_UP))
            )


def _order_book(location, ids):
    """Read one staging snapshot per page. Each loss gets its own stock calculation."""
    orders = defaultdict(list)
    if location and ids:
        tiers = (
            apps.get_model("markettracker", "MarketOrderSnapshot")
            .objects.filter(
                tracked_item__location=location,
                structure_id=location.location_id,
                tracked_item__item_id__in=ids,
                is_buy_order=False,
                price__gt=0,
                volume_remain__gt=0,
            )
            .order_by("price", "order_id")
            .values_list("tracked_item__item_id", "volume_remain", "price")
        )
        for tier in tiers:
            orders[tier[0]].append(tier)
    return orders


def _signature(counts):
    return sha256(repr(sorted(counts.items())).encode()).hexdigest()


def _equipment(claim):
    return Counter(
        {(i["rack"], i["type_id"]): i["quantity"] for i in claim.fitted_items or []}
    )


def prepare_comparisons(claims, fits):
    """Cache only numeric intersections. Re-evaluate visibility, scope and prices on every request."""
    actual = {c.pk: _equipment(c) for c in claims}
    expected = {f.pk: _fit_items(f) for f in fits}
    sets = [*actual.values(), *expected.values()]
    ids = {tid for items in sets for _, tid in items}
    types = {
        pk: (name, category)
        for pk, name, category in ItemType.objects.filter(pk__in=ids).values_list(
            "pk", "name", "group__category_id"
        )
    }
    # Top-level charges sometimes have the same inventory flag as their launcher.
    excluded = {pk for pk, (_, category) in types.items() if category in (8, 18)}
    for quantities in sets:
        for key in list(quantities):
            if key[1] in excluded:
                del quantities[key]

    by_hull = defaultdict(list)
    for fit in fits:
        if expected[fit.pk]:
            by_hull[fit.ship_type_id].append(
                (fit, expected[fit.pk], _signature(expected[fit.pk]))
            )
    pairs = {}
    for claim in claims:
        if claim.fitted_items is None:
            continue
        lost = actual[claim.pk]
        sig = _signature(lost)
        for fit, need, required_sig in by_hull[claim.ship_id]:
            key = f"aasrp:match:1:{sig}:{required_sig}"
            pairs[claim.pk, fit.pk] = (key, lost, need)
    hits = cache.get_many([v[0] for v in pairs.values()]) if pairs else {}
    misses = {}
    scores = {}
    for pair, (key, lost, need) in pairs.items():
        if key not in hits:
            hits[key] = misses[key] = (lost & need).total()
        # Sørensen–Dice coefficient over module counts. Compare exact fractions, never rounded labels.
        scores[pair] = Fraction(2 * hits[key], lost.total() + need.total())
    if misses:
        cache.set_many(misses, timeout=86400)
    return actual, by_hull, scores, types


def _scope(link, user):
    docs = doctrines_for(user)
    if link.matching_mode == link.MatchMode.AUTO:
        return docs
    if link.matching_mode == link.MatchMode.SELECTED:
        return docs.filter(pk__in=link.doctrine_ids or [])
    doc = doctrine_for_link(user, link)
    return docs.filter(pk=doc.pk) if doc else docs.none()


def _percent(score):
    # Never label a near-perfect fit as 100%, or round past a manual-review boundary.
    percent = round(100 * score)
    for bound in (100, 90, 75):
        if score * 100 < bound:
            percent = min(percent, bound - 1)
    return percent


def _review_one(claim, variants, scores, actual, types, selected_fit):
    ranked = sorted(variants, key=lambda v: (-scores[claim.pk, v[0].pk], v[0].pk))
    best = ranked[0]
    best_score = scores[claim.pk, best[0].pk]
    tied = any(
        scores[claim.pk, f.pk] == best_score and need != best[1]
        for f, need, sig in ranked[1:]
    )
    chosen = claim.fit_choice or {}
    confirmed = next(
        (
            v
            for v in ranked
            if chosen.get("fit") == v[0].pk
            and chosen.get("signature") == v[2]
            and chosen.get("link") == claim.srp_link_id
        ),
        None,
    )
    current = next(
        (v for v in ranked if str(v[0].pk) == str(selected_fit)), confirmed or best
    )
    fit, expected, sig = current
    score = scores[claim.pk, fit.pk]
    saved = current is confirmed
    preview = current is not (confirmed or best)
    manual = not saved and (preview or tied or score < Fraction(3, 4) or bool(chosen))
    rows = compare(expected, actual)
    for row in rows:
        row["name"] = types.get(row["type_id"], (None,))[0] or _("Type %(id)s") % {
            "id": row["type_id"]
        }
    options = [
        {
            "fit": f,
            "percent": _percent(scores[claim.pk, f.pk]),
            "closest": scores[claim.pk, f.pk] == best_score,
            "doctrines": f.visible_doctrines,
        }
        for f, need, signature in ranked
    ]
    return dict(
        fit=fit,
        doctrine=fit.visible_doctrines[0],
        doctrines=fit.visible_doctrines,
        options=options,
        rows=rows,
        differences=sum(r["different"] for r in rows),
        percent=_percent(score),
        matched=sum(r["eligible"] for r in rows),
        expected=expected.total(),
        actual=actual.total(),
        confirmed=saved,
        preview=preview,
        tied=tied,
        manual=manual,
        stale=bool(chosen and not confirmed),
        choice={"link": claim.srp_link_id, "fit": fit.pk, "signature": sig},
        has_choice=bool(chosen),
        can_choose=claim.request_status != claim.Status.APPROVED,
    )


def approval_snapshot(review):
    """Freeze a review independently of the amount the officer actually approved."""
    if not review or not review.get("fit") or review.get("manual"):
        return None
    data = {
        key: review[key]
        for key in (
            "rows",
            "percent",
            "matched",
            "expected",
            "actual",
            "differences",
            "confirmed",
            "price_source",
            "used_jita",
            "jita_stale",
            "shortage",
            "hull",
            "fitted_total",
            "deduction",
            "amount",
        )
        if key in review
    }
    for key in ("fit", "doctrine", "location"):
        if key in review:
            obj = review[key]
            data[key] = {"pk": obj.pk, "name": obj.name}
    if level := review.get("platinum"):
        data["platinum"] = {
            "insurance_cost": level.insurance_cost,
            "insurance_payout": level.insurance_payout,
        }
    data["frozen"] = True
    data["recorded"] = timezone.now().isoformat()
    return json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def _historical(claim, visible, user):
    saved = claim.approved_review
    if not saved:
        return {"error": _("No fit review was recorded at approval.")}
    if (saved["fit"]["pk"], saved["doctrine"]["pk"]) not in visible:
        return {"error": _("The recorded fit is no longer accessible.")}
    snapshot = dict(saved)
    if not can_use_market(user):
        for k in (
            "amount",
            "price_source",
            "used_jita",
            "jita_stale",
            "shortage",
            "location",
            "platinum",
            "deduction",
            "hull",
            "fitted_total",
        ):
            snapshot.pop(k, None)
        snapshot["rows"] = [
            {
                k: v
                for k, v in row.items()
                if k
                in (
                    "type_id",
                    "name",
                    "rack",
                    "status",
                    "eligible",
                    "expected",
                    "actual",
                    "different",
                )
            }
            for row in saved["rows"]
        ]
    if "location" not in snapshot and "price_source" not in snapshot:
        snapshot["market_error"] = _("No accessible price breakdown was recorded.")
    return snapshot


def reviews_for(claims, user, selected_fit=None):
    """Review one link's current page in batches without fetching killmails."""
    if not claims or not can_use_fittings(user):
        return {}
    link = claims[0].srp_link
    docs = _scope(link, user)
    pending = [c for c in claims if c.request_status != c.Status.APPROVED]
    fits = (
        list(candidate_fits(user, docs, {c.ship_id for c in pending}))
        if pending
        else []
    )
    actual, by_hull, scores, types = prepare_comparisons(pending, fits)
    ready = []
    frozen_hulls = {c.ship_id for c in claims if c.approved_review}
    visible = set()
    if frozen_hulls:
        visible = {
            (f.pk, d.pk)
            for f in candidate_fits(user, doctrines_for(user), frozen_hulls)
            for d in f.visible_doctrines
        }
    result = {}
    for c in claims:
        if c.request_status == c.Status.APPROVED:
            result[c.pk] = _historical(c, visible, user)
        elif not by_hull[c.ship_id]:
            result[c.pk] = {
                "error": _(
                    "No accessible doctrine fit for this hull. Review it manually."
                ),
                "unknown": True,
            }
        elif c.fitted_items is None:
            result[c.pk] = {
                "load_items": bool(c.killmail_id),
                "error": _("This request has no saved equipment list."),
            }
        else:
            review = _review_one(
                c, by_hull[c.ship_id], scores, actual[c.pk], types, selected_fit
            )
            if review["manual"]:
                review["market_error"] = _("Confirm a fit to calculate suggested SRP.")
            elif not can_use_market(user):
                review["market_error"] = _("Prices require Market Tracker access.")
            else:
                ready.append((c, review))
            result[c.pk] = review
    _price_reviews(link, user, ready)
    return result


def build_review(claim, user, selected_fit=None):
    return reviews_for([claim], user, selected_fit).get(claim.pk)


def record_approvals(claims, user):
    if can_use_fittings(user):
        prefetch_related_objects(claims, "srp_link", "insurance")
    reviews = reviews_for(claims, user)
    for claim in claims:
        claim.approved_review = approval_snapshot(reviews.get(claim.pk))


def retrieve_equipment(claim):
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
    return equipment


def load_equipment(claim):
    equipment = retrieve_equipment(claim)
    if equipment is not None:
        type(claim).objects.filter(
            pk=claim.pk,
            fitted_items__isnull=True,
            srp_link_id=claim.srp_link_id,
            request_status=claim.request_status,
        ).update(fitted_items=equipment)
        claim.refresh_from_db(fields=["fitted_items"])
