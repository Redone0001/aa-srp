"""SRP fit and valuation tests. Integration cases run against the optional apps."""

# Standard Library
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

# Third Party
from eve_sde.models import ItemCategory, ItemGroup, ItemType

# Django
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.groupmanagement.models import Group

# AA SRP
from aasrp.fit_review import build_review, compare, extract_equipment, quote
from aasrp.models import Insurance, SrpLink, SrpRequest
from aasrp.tests import BaseTestCase
from aasrp.tests.utils import create_fake_user


class EquipmentTests(BaseTestCase):
    def test_only_equipped_racks_and_no_nested_items(self):
        actual = extract_equipment(
            [
                {
                    "flag": 27,
                    "item_type_id": 201,
                    "quantity_dropped": 1,
                    "quantity_destroyed": 1,
                    "items": [
                        {"flag": 27, "item_type_id": 442, "quantity_destroyed": 100}
                    ],
                },
                {"flag": 34, "item_type_id": 201, "quantity_destroyed": 1},
                {"flag": 19, "item_type_id": 202, "quantity_destroyed": 1},
                {"flag": 18, "item_type_id": 203, "quantity_dropped": 1},
                {"flag": 92, "item_type_id": 204, "quantity_destroyed": 1},
                {"flag": 125, "item_type_id": 205, "quantity_dropped": 1},
                {"flag": 5, "item_type_id": 201, "quantity_dropped": 200},
                {"flag": 87, "item_type_id": 122, "quantity_dropped": 5},
            ]
        )
        self.assertEqual(
            {(i["rack"], i["type_id"]): i["quantity"] for i in actual},
            {
                ("HiSlot", 201): 3,
                ("MedSlot", 202): 1,
                ("LoSlot", 203): 1,
                ("RigSlot", 204): 1,
                ("SubSystemSlot", 205): 1,
            },
        )

    def test_incomplete_equipment_is_not_an_empty_ship(self):
        self.assertIsNone(extract_equipment(None))
        self.assertIsNone(extract_equipment([{"flag": 27, "item_type_id": 42}]))
        self.assertEqual(extract_equipment([]), [])

    def test_caps_quantities_and_rejects_wrong_rack(self):
        rows = compare(
            Counter({("HiSlot", 1): 2, ("MedSlot", 2): 3, ("LoSlot", 3): 1}),
            Counter({("HiSlot", 1): 3, ("MedSlot", 2): 1, ("HiSlot", 3): 1}),
        )
        self.assertEqual(
            [(r["expected"], r["actual"], r["eligible"]) for r in rows],
            [(2, 3, 2), (0, 1, 0), (3, 1, 1), (1, 0, 0)],
        )
        self.assertTrue(all(r["different"] for r in rows))

    def test_price_depth_is_shared_across_rows(self):
        rows = [
            {"type_id": 1, "eligible": 2},
            {"type_id": 1, "eligible": 2},
            {"type_id": 2, "eligible": 0},
        ]
        quote(rows, [(1, 1, 1.10), (1, 2, 2.25)])
        self.assertEqual(rows[0]["cost"], Decimal("3.35"))
        self.assertEqual(rows[1]["short"], 1)
        self.assertNotIn("cost", rows[1])
        self.assertNotIn("cost", rows[2])


@skipUnless(apps.is_installed("fittings"), "Fittings integration")
class FittingsOnlyTests(BaseTestCase):
    def test_compare_subsystems_without_market_access(self):
        # Third Party
        from fittings.models import Doctrine, Fitting, FittingItem

        reviewer = create_fake_user(
            91022,
            "Officer",
            permissions=[
                "aasrp.basic_access",
                "aasrp.manage_srp_requests",
                "fittings.access_fittings",
            ],
        )
        hull = ItemType.objects.create(pk=301, name="Loki")
        module = ItemType.objects.create(pk=302, name="Loki Core")
        doctrine = Doctrine.objects.create(name="Strategic cruisers")
        fit = Fitting.objects.create(
            name="Loki", ship_type=hull, ship_type_type_id=hull.pk
        )
        doctrine.fittings.add(fit)
        FittingItem.objects.create(
            fit=fit,
            type_id=module.pk,
            type_fk=module,
            flag="SubSystemSlot0",
            quantity=1,
        )
        claim = SrpRequest(
            srp_link=SrpLink(fleet_doctrine=doctrine.name),
            ship=hull,
            fitted_items=extract_equipment(
                [{"flag": 128, "item_type_id": module.pk, "quantity_destroyed": 1}]
            ),
        )
        review = build_review(claim, reviewer)
        self.assertEqual(review["fit"], fit)
        self.assertEqual(review["differences"], 0)
        self.assertEqual(review["rows"][0]["eligible"], 1)
        self.assertNotIn("amount", review)


@skipUnless(
    apps.is_installed("markettracker") and apps.is_installed("fittings"),
    "Optional Market Tracker and Fittings integration",
)
class ReviewTests(BaseTestCase):
    @classmethod
    def setUpTestData(cls):
        # Third Party
        from eveuniverse.models import EveCategory, EveGroup, EveType
        from fittings.models import Doctrine, Fitting, FittingItem
        from markettracker.models import (
            MarketOrderSnapshot,
            TrackedItem,
            TrackedLocation,
        )

        cls.manager = create_fake_user(
            91005,
            "Review Lead",
            permissions=[
                "aasrp.basic_access",
                "aasrp.manage_srp",
                "fittings.access_fittings",
                "markettracker.basic_access",
            ],
        )
        cls.pilot = create_fake_user(91006, "Pilot", permissions=["aasrp.basic_access"])
        cls.location = TrackedLocation.objects.create(
            name="Fleet staging", is_default=True, location_id=1070000000001
        )
        cls.doctrine = Doctrine.objects.create(name="Heavy assault cruisers")
        cls.link = SrpLink.objects.create(
            fleet_time=timezone.now(),
            creator=cls.manager,
            srp_name="Northern defence",
            fleet_doctrine=cls.doctrine.name,
        )
        hull = ItemType.objects.create(id=901, name="Cerberus")
        cls.fit = Fitting.objects.create(
            name="Cerberus • Fleet support", ship_type=hull, ship_type_type_id=hull.pk
        )
        cls.other = Fitting.objects.create(
            name="Cerberus • Brawler", ship_type=hull, ship_type_type_id=hull.pk
        )
        cls.doctrine.fittings.add(cls.other, cls.fit)
        category = EveCategory.objects.create(id=91, name="Test", published=True)
        group = EveGroup.objects.create(
            id=91, name="Fleet modules", eve_category=category, published=True
        )
        charge_group = ItemGroup.objects.create(
            id=20,
            name="Charges",
            category=ItemCategory.objects.create(id=8, name="Charge"),
        )
        for tid, name, flag, qty in [
            (902, "Heavy Assault Missile Launcher II", "HiSlot0", 3),
            (903, "Large Shield Extender II", "MedSlot0", 1),
            (904, "Ballistic Control System II", "LoSlot1", 1),
            (905, "Medium Core Defense Field Extender II", "RigSlot0", 1),
            (906, "Damage Control I", "LoSlot0", 1),
            (907, "Scourge Rage Heavy Assault Missile", "Cargo", 200),
        ]:
            item = ItemType.objects.create(
                id=tid, name=name, group=charge_group if tid == 907 else None
            )
            FittingItem.objects.create(
                fit=cls.other if tid == 906 else cls.fit,
                type_id=tid,
                type_fk=item,
                flag=flag,
                quantity=qty,
            )
        for tid, price, volume in [
            (901, 180000000, 1),
            (902, 1200000, 1),
            (903, 2000000, 1),
            (905, 4000000, 1),
        ]:
            et = EveType.objects.create(
                id=tid,
                name=str(tid),
                description="",
                eve_group=group,
                published=True,
                enabled_sections=0,
            )
            tracked = TrackedItem.objects.create(location=cls.location, item=et)
            MarketOrderSnapshot.objects.create(
                tracked_item=tracked,
                structure_id=cls.location.location_id,
                order_id=tid,
                issued=timezone.now(),
                price=price,
                volume_remain=volume,
            )
        cls.launcher = TrackedItem.objects.get(item_id=902)
        for order, price, qty, buy, structure in [
            (111, 1400000, 2, False, cls.location.location_id),
            (112, 0.01, 99, True, cls.location.location_id),
            (113, 0.05, 99, False, 999),
            (114, 0.02, 0, False, cls.location.location_id),
        ]:
            MarketOrderSnapshot.objects.create(
                tracked_item=cls.launcher,
                structure_id=structure,
                order_id=order,
                issued=timezone.now(),
                price=price,
                volume_remain=qty,
                is_buy_order=buy,
            )
        cls.items = [
            {"flag": 32, "item_type_id": 902, "quantity_destroyed": 1},
            {"flag": 30, "item_type_id": 902, "quantity_dropped": 1},
            {"flag": 27, "item_type_id": 907, "quantity_dropped": 20},
            {"flag": 21, "item_type_id": 903, "quantity_destroyed": 2},
            {"flag": 11, "item_type_id": 906, "quantity_destroyed": 1},
            {"flag": 94, "item_type_id": 905, "quantity_destroyed": 1},
            {"flag": 5, "item_type_id": 904, "quantity_destroyed": 1},
        ]
        cls.claim = SrpRequest.objects.create(
            ship=hull,
            creator=cls.pilot,
            character=cls.pilot.profile.main_character,
            srp_link=cls.link,
            killmail_id=99114,
            fitted_items=extract_equipment(cls.items),
            payout_amount=111,
            loss_amount=999999999,
        )
        cls.insurance = Insurance.objects.create(
            srp_request=cls.claim,
            insurance_level="Platinum",
            insurance_cost=12000000,
            insurance_payout=40000000,
        )
        cls.details = reverse(
            "aasrp:ajax_srp_request_additional_information",
            args=[cls.link.srp_code, cls.claim.request_code],
        )

    def setUp(self):
        self.client.force_login(self.manager)

    def test_suggested_payout_uses_correct_fit_prices_and_net_insurance(self):
        review = build_review(self.claim, self.manager)
        self.assertEqual(review["fit"], self.fit)
        self.assertEqual(review["differences"], 4)
        self.assertEqual(review["fitted_total"], 8600000)
        self.assertEqual(review["amount"], 160600000)
        response = self.client.get(self.details)
        self.assertContains(response, 'data-amount="160600000"')
        for label in (
            "Too few",
            "Extra",
            "Wrong module",
            "Missing",
            "Damage Control I",
            "Fleet staging",
        ):
            self.assertContains(response, label)
        self.assertNotContains(response, "Scourge Rage")
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.payout_amount, 111)
        self.assertEqual(self.claim.request_status, SrpRequest.Status.PENDING)

    def test_pilot_never_receives_reviewer_prices(self):
        self.client.force_login(self.pilot)
        self.assertNotContains(self.client.get(self.details), "aasrp-review")

    def test_legacy_load_is_verified_and_once_only(self):
        self.claim.fitted_items = None
        self.claim.save()
        with patch("aasrp.managers.SrpRequestManager.get_zkillboard_data") as fetch:
            self.assertContains(
                self.client.get(self.details), "Load killmail equipment"
            )
            fetch.assert_not_called()
            fetch.return_value = {
                "killmail_id": self.claim.killmail_id,
                "victim": {"ship_type_id": 1, "items": self.items},
            }
            self.assertNotContains(self.client.post(self.details), "data-amount")
            fetch.return_value = {
                "killmail_id": self.claim.killmail_id,
                "victim": {
                    "character_id": 91006,
                    "ship_type_id": 901,
                    "items": self.items,
                },
            }
            self.assertContains(
                self.client.post(self.details), 'data-amount="160600000"'
            )
            self.client.post(self.details)
            self.assertEqual(fetch.call_count, 2)

    def test_no_partial_recommendation_when_prices_missing(self):
        self.launcher.delete()
        response = self.client.get(self.details)
        self.assertContains(response, "Short by 2")
        self.assertNotContains(response, "data-amount=")

    def test_no_platinum_or_missing_location(self):
        self.insurance.delete()
        self.assertNotContains(self.client.get(self.details), "data-amount=")
        self.location.is_active = False
        self.location.save()
        response = self.client.get(self.details)
        self.assertContains(response, "Select an active staging")
        self.assertNotContains(response, "data-amount=")

    def test_switch_fit_only_within_same_doctrine_and_hull(self):
        review = build_review(self.claim, self.manager, str(self.other.pk))
        self.assertEqual(review["fit"], self.other)
        self.doctrine.fittings.remove(self.other)
        self.assertEqual(
            build_review(self.claim, self.manager, str(self.other.pk))["fit"], self.fit
        )
        self.doctrine.fittings.clear()
        self.assertNotContains(self.client.get(self.details), "data-amount=")

    def test_category_access_and_ambiguous_names(self):
        # Third Party
        from fittings.models import Category, Doctrine

        category = Category.objects.create(name="Restricted")
        group = Group.objects.create(name="Special operations")
        category.groups.add(group)
        category.doctrines.add(self.doctrine)
        self.assertNotContains(
            self.client.get(self.details), "Cerberus • Fleet support"
        )
        self.assertNotContains(
            self.client.get(reverse("aasrp:add_srp_link")), self.doctrine.name
        )
        self.manager.groups.add(group)
        Doctrine.objects.create(name=self.doctrine.name)
        self.assertNotContains(self.client.get(self.details), "data-amount=")
        self.client.post(
            reverse("aasrp:edit_srp_link", args=[self.link.srp_code]),
            {"linked_doctrine": self.doctrine.pk, "staging": self.location.pk},
        )
        self.link.refresh_from_db()
        self.assertEqual(self.link.fittings_doctrine_id, self.doctrine.pk)
        self.assertEqual(self.link.staging_location_id, self.location.pk)
        self.assertContains(self.client.get(self.details), 'data-amount="160600000"')

    def test_individual_fit_visibility_applies_even_with_explicit_id(self):
        # Third Party
        from fittings.models import Category

        category = Category.objects.create(name="Capital pilots")
        group = Group.objects.create(name="Dreadnoughts")
        category.groups.add(group)
        category.fittings.add(self.fit)
        response = self.client.get(self.details, {"fit": self.fit.pk})
        self.assertNotContains(response, self.fit.name)
        self.assertContains(response, self.other.name)
        self.manager.groups.add(group)
        self.assertContains(self.client.get(self.details), self.fit.name)

    def test_reviewer_without_market_access_sees_comparison_only(self):
        reviewer = create_fake_user(
            91009,
            "Reviewer without market",
            permissions=[
                "aasrp.basic_access",
                "aasrp.manage_srp_requests",
                "fittings.access_fittings",
            ],
        )
        self.client.force_login(reviewer)
        response = self.client.get(self.details)
        self.assertContains(response, "Wrong module")
        self.assertNotContains(response, self.location.name)
        self.assertNotContains(response, "data-amount=")

    def test_equipment_saved_during_eligible_submission(self):
        group = Group.objects.create(name="Fleet members")
        self.link.allowed_groups.add(group)
        self.pilot.groups.add(group)
        self.pilot.character_ownerships.get_or_create(
            character=self.pilot.profile.main_character
        )
        self.client.force_login(self.pilot)
        victim = {"character_id": 91006, "ship_type_id": 901, "items": self.items}
        with (
            patch(
                "aasrp.managers.SrpRequestManager.get_zkillboard_data",
                return_value={
                    "killmail_id": 99115,
                    "victim": victim,
                    "zkb": {"totalValue": 999999999, "hash": "hash"},
                },
            ),
            patch(
                "aasrp.managers.SrpRequestManager.get_insurance_for_ship_type",
                return_value=SimpleNamespace(
                    levels=[
                        SimpleNamespace(name="Platinum", cost=12000000, payout=40000000)
                    ]
                ),
            ),
            patch("aasrp.views.general.notify_srp_team"),
        ):
            response = self.client.post(
                reverse("aasrp:request_srp", args=[self.link.srp_code]),
                {
                    "killboard_link": "https://zkillboard.com/kill/99115/",
                    "additional_info": "Fleet loss",
                },
            )
        self.assertEqual(response.status_code, 302)
        claim = SrpRequest.objects.get(killmail_id=99115)
        self.assertEqual(claim.fitted_items, extract_equipment(self.items))
        self.assertEqual(build_review(claim, self.manager)["amount"], 160600000)
        claim.refresh_from_db()
        self.assertEqual(claim.payout_amount, 0)
        self.assertEqual(claim.request_status, SrpRequest.Status.PENDING)

    def test_legacy_esi_fallback_checks_kill_id(self):
        self.claim.fitted_items = None
        self.claim.save()
        victim = SimpleNamespace(
            model_dump=lambda: {
                "character_id": 91006,
                "ship_type_id": 901,
                "items": self.items,
            }
        )
        with (
            patch(
                "aasrp.managers.SrpRequestManager.get_zkillboard_data",
                return_value={"killmail_id": 99114, "zkb": {"hash": "hash"}},
            ),
            patch("aasrp.providers.esi.esi"),
            patch("aasrp.providers.esi.ESIHandler.result") as result,
        ):
            result.return_value = SimpleNamespace(killmail_id=99000, victim=victim)
            self.assertNotContains(self.client.post(self.details), "data-amount=")
            result.return_value = SimpleNamespace(killmail_id=99114, victim=victim)
            self.assertContains(
                self.client.post(self.details), 'data-amount="160600000"'
            )

    def test_exact_match_any_slot_and_zero_floor(self):
        # Third Party
        from markettracker.models import MarketOrderSnapshot

        self.fit.items.filter(type_id=904).delete()
        self.claim.fitted_items = extract_equipment(
            [
                {"flag": 34, "item_type_id": 902, "quantity_destroyed": 3},
                {"flag": 19, "item_type_id": 903, "quantity_dropped": 1},
                {"flag": 94, "item_type_id": 905, "quantity_dropped": 1},
            ]
        )
        self.claim.save()
        review = build_review(self.claim, self.manager)
        self.assertEqual(review["differences"], 0)
        self.assertEqual(review["amount"], 162000000)
        MarketOrderSnapshot.objects.filter(order_id=901).update(price=1)
        self.assertContains(self.client.get(self.details), 'data-amount="0"')

    def test_retired_structure_can_be_replaced_without_accidental_reset(self):
        self.link.staging_location_id = 99999
        self.link.save()
        edit = reverse("aasrp:edit_srp_link", args=[self.link.srp_code])
        self.assertContains(self.client.get(edit), "Keep unavailable selection")
        self.client.post(edit, {"staging": ""})
        self.link.refresh_from_db()
        self.assertEqual(self.link.staging_location_id, 99999)
        self.client.post(edit, {"staging": self.location.pk})
        self.link.refresh_from_db()
        self.assertEqual(self.link.staging_location_id, self.location.pk)
