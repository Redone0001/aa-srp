"""Access checks cover the table, direct links and JSON endpoints separately."""

# Standard Library
from unittest.mock import patch

# Third Party
from eve_sde.models import ItemType

# Django
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.groupmanagement.models import Group

# AA SRP
from aasrp.helper.notification import notify_srp_team
from aasrp.models import SrpLink, SrpRequest
from aasrp.tests import BaseTestCase
from aasrp.tests.utils import create_fake_user


class RestrictedLinkTests(BaseTestCase):
    @classmethod
    def setUpTestData(cls):
        basic = ["aasrp.basic_access"]
        cls.manager = create_fake_user(
            91001, "Manager", permissions=basic + ["aasrp.manage_srp"]
        )
        cls.pilot = create_fake_user(91002, "Pilot", permissions=basic)
        cls.fc = create_fake_user(
            91003, "Fleet commander", permissions=basic + ["aasrp.create_srp"]
        )
        cls.alpha = Group.objects.create(name="Logistics")
        cls.beta = Group.objects.create(name="Command")
        cls.link = SrpLink.objects.create(
            fleet_time=timezone.now(),
            srp_name="Restricted operation",
            creator=cls.manager,
            total_cost=98765,
            group_restricted=True,
        )
        cls.link.allowed_groups.set([cls.alpha, cls.beta])
        cls.public = SrpLink.objects.create(
            fleet_time=timezone.now(),
            srp_name="Open operation",
            creator=cls.manager,
            total_cost=123,
        )
        cls.claim = SrpRequest.objects.create(
            creator=cls.pilot,
            srp_link=cls.link,
            ship=ItemType.objects.create(pk=444, name="Ship"),
            character=cls.pilot.profile.main_character,
        )
        cls.details = reverse(
            "aasrp:ajax_srp_request_additional_information",
            args=[cls.link.srp_code, cls.claim.request_code],
        )
        cls.submit = reverse("aasrp:request_srp", args=[cls.link.srp_code])
        cls.edit = reverse("aasrp:edit_srp_link", args=[cls.link.srp_code])

    def setUp(self):
        self.client.force_login(self.pilot)

    def test_hidden_from_dashboard_picker_total_and_history(self):
        self.assertEqual(
            self.client.get(reverse("aasrp:srp_links")).context["total_srp_cost"], 123
        )
        self.assertNotContains(
            self.client.get(reverse("aasrp:ajax_get_srp_links")), self.link.srp_code
        )
        for endpoint in ("ajax_dashboard_srp_links_data", "ajax_own_srp_requests_data"):
            response = self.client.post(
                reverse("aasrp:" + endpoint),
                {
                    "draw": 1,
                    "start": 0,
                    "length": 10,
                    "columns[0][searchable]": "false",
                },
            )
            self.assertNotContains(response, self.link.srp_code)
            self.assertNotContains(response, self.link.srp_name)
        self.assertEqual(self.client.get(self.details).status_code, 404)

    @patch("aasrp.managers.SrpRequestManager.get_killmail_data")
    def test_cannot_use_direct_links_get_or_post(self, fetch):
        self.assertRedirects(self.client.get(self.submit), reverse("aasrp:srp_links"))
        self.assertRedirects(
            self.client.post(
                self.submit, {"killboard_link": "https://zkillboard.com/kill/1234/"}
            ),
            reverse("aasrp:srp_links"),
        )
        fetch.assert_not_called()
        self.assertEqual(SrpRequest.objects.count(), 1)

    def test_any_membership_and_no_double_count(self):
        self.pilot.groups.add(self.beta)
        self.assertEqual(self.client.get(self.submit).status_code, 200)
        self.assertContains(
            self.client.get(reverse("aasrp:ajax_get_srp_links")), self.link.srp_code
        )
        self.assertEqual(self.client.get(self.details).status_code, 200)
        self.pilot.groups.add(self.alpha)
        self.assertEqual(SrpLink.total_srp_cost(self.pilot), 98888)
        self.assertEqual(SrpLink.objects.for_user(self.pilot).count(), 2)
        self.pilot.groups.remove(self.alpha, self.beta)
        self.assertEqual(self.client.get(self.details).status_code, 404)

    @patch("aasrp.views.general.notify_srp_team")
    @patch("aasrp.managers.SrpRequestManager.get_insurance_for_ship_type")
    @patch("aasrp.managers.SrpRequestManager.get_killmail_data")
    def test_membership_revoked_during_submission(self, fetch, insurance, notify):
        self.pilot.groups.add(self.alpha)
        self.pilot.character_ownerships.get_or_create(
            character=self.pilot.profile.main_character
        )
        fetch.return_value = {
            "killmail_id": "12341",
            "victim_id": 91002,
            "ship_type_id": 444,
            "ship_value": 50000,
        }
        insurance.side_effect = lambda **kwargs: self.pilot.groups.remove(self.alpha)
        self.client.post(
            self.submit,
            {
                "killboard_link": "https://zkillboard.com/kill/12341/",
                "additional_info": "Fleet loss",
            },
        )
        insurance.assert_called_once()
        self.assertFalse(SrpRequest.objects.filter(killmail_id=12341).exists())
        notify.assert_not_called()

    def test_group_member_cannot_read_other_pilots_claim(self):
        self.fc.groups.add(self.alpha)
        self.client.force_login(self.fc)
        self.assertEqual(self.client.get(self.details).status_code, 404)

    def test_manager_can_review_but_cannot_claim_or_move_ineligible_pilot(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.details).status_code, 200)
        self.assertEqual(self.client.get(self.submit).status_code, 302)
        claim = SrpRequest.objects.create(srp_link=self.public, creator=self.pilot)
        url = reverse(
            "aasrp:ajax_srp_request_change_srp_link",
            args=[self.public.srp_code, claim.request_code],
        )
        result = self.client.post(
            url, {"newSrpLink": self.link.srp_code}, content_type="application/json"
        )
        self.assertFalse(result.json()["success"])
        claim.refresh_from_db()
        self.assertEqual(claim.srp_link, self.public)

    def test_deleting_last_group_fails_closed(self):
        self.alpha.delete()
        self.beta.delete()
        self.assertEqual(self.client.get(self.submit).status_code, 302)
        self.client.force_login(self.manager)
        self.client.post(
            self.edit,
            {"audience_present": "1", "aar_link": "https://example.org/report"},
        )
        self.link.refresh_from_db()
        self.assertTrue(self.link.group_restricted)
        self.client.post(self.edit, {"audience_present": "1", "reopen_to_all": "1"})
        self.link.refresh_from_db()
        self.assertFalse(self.link.group_restricted)

    @patch("aasrp.helper.notification.send_message_to_discord_channel")
    @patch("aasrp.models.Setting.objects.get_setting", return_value=123)
    def test_staff_channel_omits_restricted_details(self, _setting, send):
        notify_srp_team(self.claim)
        message = send.call_args.kwargs["message"]
        self.assertIn(reverse("aasrp:srp_links"), message)
        for value in (
            self.link.srp_code,
            self.link.srp_name,
            self.claim.request_code,
            self.claim.character.character_name,
        ):
            self.assertNotIn(value, message)

    def test_audience_changes_only_on_explicit_update(self):
        self.client.force_login(self.manager)
        self.client.post(self.edit, {"aar_link": "https://example.org/report"})
        self.assertEqual(self.link.allowed_groups.count(), 2)
        self.client.post(self.edit, {"allowed_groups": [self.beta.pk]})
        self.assertEqual(list(self.link.allowed_groups.all()), [self.beta])
        self.client.post(self.edit, {"audience_present": "1"})
        self.link.refresh_from_db()
        self.assertFalse(self.link.group_restricted)
        self.assertFalse(self.link.allowed_groups.exists())
        self.assertTrue(
            SrpLink.objects.for_user(self.pilot).filter(pk=self.link.pk).exists()
        )

    def test_create_and_validate_audience(self):
        self.client.force_login(self.manager)
        form = {
            "fleet_time": "2026-01-03 15:00",
            "srp_name": "Small gang",
            "fleet_doctrine": "Caracals",
            "allowed_groups": [self.alpha.pk, self.beta.pk],
        }
        response = self.client.post(reverse("aasrp:add_srp_link"), form)
        self.assertEqual(response.status_code, 302)
        link = SrpLink.objects.get(srp_name="Small gang")
        self.assertTrue(link.group_restricted)
        self.assertEqual(link.allowed_groups.count(), 2)
        self.client.force_login(self.fc)
        self.assertEqual(
            self.client.post(reverse("aasrp:add_srp_link"), form).status_code, 200
        )
        self.assertEqual(SrpLink.objects.filter(srp_name="Small gang").count(), 1)
