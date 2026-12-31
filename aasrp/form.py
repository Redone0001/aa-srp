"""
Form definitions for the AA-SRP application.
"""

# Standard Library
import re
from typing import Any

# Django
from django import forms
from django.db.models import Q
from django.forms import ModelForm
from django.utils.functional import Promise
from django.utils.safestring import mark_safe
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

# Alliance Auth
from allianceauth.services.hooks import get_extension_logger

# AA SRP
from aasrp.app_settings import killboard_settings
from aasrp.constants import KILLBOARD_DATA
from aasrp.helper.user import get_ui_characters_for_user
from aasrp.integrations import doctrines_for, staging_locations
from aasrp.models import (
    FleetType,
    RequestComment,
    Setting,
    SrpLink,
    SrpRequest,
    UserSetting,
)
from aasrp.providers.applogger import AppLogger

zkillboard = killboard_settings("zKillboard")
zkillboard_post_esi = killboard_settings("zkillboard_post_esi")
evetools = killboard_settings("EveTools")
eve_kill = killboard_settings("EVE-KILL")

# Initialize a logger with a custom tag for the AA-SRP module
logger = AppLogger(my_logger=get_extension_logger(__name__))


def get_mandatory_form_label_text(text: str | Promise) -> str:
    """
    Generate label text for mandatory form fields by appending an asterisk.

    :param text: The label text to modify.
    :type text: str | Promise
    :return: The modified label text with an asterisk.
    :rtype: str
    """

    required_marker_label = _("This field is mandatory")
    required_marker = f'<span aria-label="{required_marker_label}" class="form-required-marker">*</span>'

    return mark_safe(
        f'<span class="form-field-required">{text} {required_marker}</span>'
    )


def sanitize_cleaned_data(cleaned_data: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    Sanitize all string values in cleaned_data:
    - Remove simple HTML tags
    - Remove control characters (but preserve line breaks and tabs)
    - Collapse intra-line whitespace and trim, preserving line breaks

    :param cleaned_data: The cleaned_data dictionary to sanitize.
    :type cleaned_data: dict[str, Any] | None
    :return: The sanitized cleaned_data dictionary.
    :rtype: dict[str, Any] | None
    """

    if not cleaned_data:
        return cleaned_data

    for field, value in list(cleaned_data.items()):
        if isinstance(value, str):
            # Remove simple HTML tags
            cleaned = re.sub(pattern=r"<[^>]*?>", repl="", string=value)

            # Remove control characters except tab (\x09), line feed (\x0a) and carriage return (\x0d)
            cleaned = re.sub(
                pattern=r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", repl="", string=cleaned
            )

            # Normalize CRLF and CR to LF
            cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")

            # Collapse spaces/tabs within each line but preserve line breaks
            lines = cleaned.split("\n")
            processed_lines = [
                re.sub(pattern=r"[ \t]+", repl=" ", string=line).strip()
                for line in lines
            ]
            cleaned = "\n".join(processed_lines)

            if cleaned != value:
                logger.debug(f"Sanitized field: {field}")

            cleaned_data[field] = cleaned

    return cleaned_data


class LinkOptionsMixin:
    """Shared link options. An AAR-only update must not reset its audience or staging."""

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.unavailable_selections = set()
        editing = bool(self.instance.pk)
        if user is None or (
            editing
            and self.instance.creator_id != user.pk
            and not user.has_perm("aasrp.manage_srp")
        ):
            self.fields.pop("allowed_groups", None)
            return
        self._configure_groups(user)

        doctrines = doctrines_for(user)
        if doctrines is not None:
            self.fields["matching_mode"] = forms.ChoiceField(
                label=_("Fit matching"),
                choices=SrpLink.MatchMode.choices,
                initial=self.instance.matching_mode,
                required=False,
                help_text=_(
                    "Automatic matching compares each loss with all accessible doctrine fits for that hull."
                ),
            )
            self.fields["selected_doctrines"] = forms.ModelMultipleChoiceField(
                label=_("Doctrines to compare"),
                queryset=doctrines,
                required=False,
                initial=self.instance.doctrine_ids or [],
                widget=forms.CheckboxSelectMultiple(),
            )
            self.fields["linked_doctrine"] = forms.ModelChoiceField(
                queryset=doctrines,
                label=_("Fittings doctrine"),
                required=False,
                empty_label=_("Match by doctrine name"),
                help_text=_(
                    "Select a doctrine if the fleet uses a different name. The lost hull determines which fits are checked."
                ),
                initial=self.instance.fittings_doctrine_id,
            )
            ids = self.instance.doctrine_ids or []
            if ids and doctrines.filter(pk__in=ids).count() != len(ids):
                # Never silently remove restricted doctrines from another editor's list.
                self.fields["selected_doctrines"].initial = []
                self.fields["selected_doctrines"].help_text = _(
                    "Some saved doctrines are unavailable. Leave all unchecked to keep the current selection, or choose a replacement list."
                )
                self.unavailable_selections.add("selected_doctrines")
        locations = staging_locations(user) if doctrines is not None else None
        if locations is not None:
            self.fields["price_source"] = forms.ChoiceField(
                label=_("Price source"),
                choices=SrpLink.PriceSource.choices,
                initial=self.instance.price_source,
                required=False,
                help_text=_(
                    "For deployments, choose Jita only. With fallback, Jita sell prices cover untracked items and quantities missing at staging."
                ),
            )
            self.fields["staging"] = forms.ModelChoiceField(
                queryset=locations,
                label=_("Staging market"),
                required=False,
                empty_label=_("Use the default staging structure"),
                initial=self.instance.staging_location_id,
                help_text=_(
                    "Use sell orders at this structure for the suggested reimbursement."
                ),
            )
        # A retired or hidden option stays private but can be replaced.
        for key in ("linked_doctrine", "staging"):
            field = self.fields.get(key)
            if (
                editing
                and field
                and field.initial
                and not field.queryset.filter(pk=field.initial).exists()
            ):
                self.unavailable_selections.add(key)
                field.empty_label = _("Keep unavailable selection")
        self.order_fields(
            [
                "srp_name",
                "fleet_time",
                "fleet_type",
                "fleet_doctrine",
                "matching_mode",
                "selected_doctrines",
                "linked_doctrine",
                "price_source",
                "staging",
                "aar_link",
                "debrief_link",
                "allowed_groups",
            ]
        )

    def _configure_groups(self, user):
        editing = bool(self.instance.pk)
        self.lost_groups = (
            editing
            and self.instance.group_restricted
            and not self.instance.allowed_groups.exists()
        )
        if (
            editing
            and self.is_bound
            and not ("audience_present" in self.data or "allowed_groups" in self.data)
        ):
            self.fields.pop("allowed_groups")
            return
        groups = self.fields["allowed_groups"]
        choices = groups.queryset
        if not user.has_perm("aasrp.manage_srp"):
            choices = choices.filter(
                Q(pk__in=user.groups.values("pk"))
                | Q(authgroup__hidden=False, authgroup__internal=False)
            )
            if (
                editing
                and self.instance.allowed_groups.exclude(pk__in=choices).exists()
            ):
                # Only a manager can change an audience containing hidden groups.
                self.fields.pop("allowed_groups")
                return
        groups.queryset = choices.order_by("name")
        groups.widget = forms.CheckboxSelectMultiple(choices=groups.choices)

    def clean(self):
        data = super().clean()
        if (
            data.get("matching_mode") == SrpLink.MatchMode.SELECTED
            and not data.get("selected_doctrines")
            and "selected_doctrines" not in self.unavailable_selections
        ):
            self.add_error("selected_doctrines", _("Select at least one doctrine."))
        return data

    def save(self, commit=True):
        if "allowed_groups" in self.cleaned_data:
            self.instance.group_restricted = bool(
                self.cleaned_data["allowed_groups"]
            ) or (self.lost_groups and not self.data.get("reopen_to_all"))
        mode = self.cleaned_data.get("matching_mode")
        if not mode and self.cleaned_data.get("linked_doctrine"):
            mode = SrpLink.MatchMode.SPECIFIC
        if mode:
            self.instance.matching_mode = mode
            if mode != SrpLink.MatchMode.SPECIFIC:
                self.instance.fittings_doctrine_id = None
            if mode != SrpLink.MatchMode.SELECTED:
                self.instance.doctrine_ids = None
            elif self.cleaned_data.get("selected_doctrines"):
                self.instance.doctrine_ids = [
                    doc.pk for doc in self.cleaned_data["selected_doctrines"]
                ]
        if source := self.cleaned_data.get("price_source"):
            self.instance.price_source = source
        for field, attr in (
            ("linked_doctrine", "fittings_doctrine_id"),
            ("staging", "staging_location_id"),
        ):
            if (
                field == "staging"
                and self.instance.price_source == SrpLink.PriceSource.JITA
            ):
                # Leave the previous staging choice available when switching back.
                continue
            if (
                field == "linked_doctrine"
                and self.instance.matching_mode != SrpLink.MatchMode.SPECIFIC
            ):
                continue
            if field in self.cleaned_data and field in self.data:
                if (
                    field in self.unavailable_selections
                    and not self.cleaned_data[field]
                ):
                    continue
                setattr(
                    self.instance, attr, getattr(self.cleaned_data[field], "pk", None)
                )
        return super().save(commit=commit)


class SrpLinkForm(LinkOptionsMixin, ModelForm):
    """
    Form for creating a new SRP link.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        """
        Meta options for the SrpLinkForm.
        """

        model = SrpLink
        fields = [
            "srp_name",
            "fleet_time",
            "fleet_type",
            "fleet_doctrine",
            "aar_link",
            "debrief_link",
            "allowed_groups",
        ]
        labels = {
            "srp_name": get_mandatory_form_label_text(text=_("Fleet name")),
            "fleet_time": get_mandatory_form_label_text(text=_("Fleet time")),
            "fleet_type": _("Fleet type (optional)"),
            "fleet_doctrine": get_mandatory_form_label_text(text=_("Doctrine")),
            "aar_link": _("Public AAR/BR link (optional)"),
            "debrief_link": _("Internal debrief link (optional)"),
        }
        querysets = {
            "fleet_type": FleetType.objects.filter(is_enabled=True),
        }
        widgets = {
            "srp_name": forms.TextInput(attrs={"placeholder": _("Fleet name")}),
            "fleet_time": forms.DateTimeInput(
                attrs={"autocomplete": "off", "placeholder": _("Fleet time")}
            ),
            "fleet_type": forms.Select(attrs={"placeholder": _("Fleet type")}),
            "fleet_doctrine": forms.TextInput(
                attrs={
                    "placeholder": _("Doctrine"),
                    "data-datalist": "aasrp-doctrine-list",
                    "data-full-width": "true",
                }
            ),
            "aar_link": forms.URLInput(attrs={"placeholder": _("AAR/BR link")}),
            "debrief_link": forms.URLInput(attrs={"placeholder": _("Debrief link")}),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class SrpLinkUpdateForm(LinkOptionsMixin, ModelForm):
    """
    Form for updating an existing SRP link.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        """
        Meta options for the SrpLinkUpdateForm.
        """

        model = SrpLink
        fields = ["aar_link", "debrief_link", "allowed_groups"]
        labels = {
            "aar_link": _("Public AAR/BR link (optional)"),
            "debrief_link": _("Internal debrief link (optional)"),
        }
        widgets = {
            "aar_link": forms.URLInput(attrs={"placeholder": _("AAR/BR link")}),
            "debrief_link": forms.URLInput(attrs={"placeholder": _("Debrief link")}),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class SrpRequestForm(ModelForm):
    """
    Form for submitting a new SRP request.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        """
        Meta options for the SrpRequestForm.
        """

        model = SrpRequest
        fields = ["killboard_link", "additional_info"]
        help_texts = {
            "killboard_link": format_lazy(
                _(
                    "Find your killmail on {zkillboard_base_url}, {evetools_base_url} or "
                    "{eve_kill_base_url} and paste the link here, or paste the external "
                    "link from your in-game kill report."
                ),
                zkillboard_base_url=zkillboard["base_url"],
                evetools_base_url=evetools["base_url"],
                eve_kill_base_url=eve_kill["base_url"],
            ),
            "additional_info": _(
                "Please tell us about the circumstances of your untimely demise. "
                "Who was the FC, what doctrine was called, have changes to the fit "
                "been requested and so on. Be as detailed as you can."
            ),
        }
        labels = {
            "killboard_link": get_mandatory_form_label_text(text=_("Killboard link")),
            "additional_info": _("Additional information"),
        }
        widgets = {
            "killboard_link": forms.URLInput(
                attrs={"placeholder": _("Killboard link")}
            ),
            "additional_info": forms.Textarea(
                attrs={
                    "placeholder": _("Additional information"),
                    "rows": 10,
                    "cols": 20,
                }
            ),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)

    def clean_killboard_link(self) -> str:
        """
        Validate and clean the killboard link provided by the user.

        :return: The cleaned killboard link.
        :rtype: str
        :raises forms.ValidationError: If the link is invalid or already exists.
        """

        killboard_link = self.cleaned_data["killboard_link"]

        # Ensure the link ends with a trailing slash if required by the kill board
        for board, data in KILLBOARD_DATA.items():
            if (
                data["requires_trailing_slash"]
                and re.match(data["base_url_regex"], killboard_link)
                and not killboard_link.endswith("/")
            ):
                logger.debug(
                    f"Adding trailing slash to killboard link for {board}: {killboard_link}"
                )

                killboard_link += "/"
                self.cleaned_data["killboard_link"] = killboard_link

        logger.debug(f"Validating killboard link: {killboard_link}")

        # Define regex patterns for accepted kill boards and killmails
        killboard_patterns = [
            zkillboard["base_url_regex"],
            zkillboard_post_esi["base_url_regex"],
            evetools["base_url_regex"],
            eve_kill["base_url_regex"],
        ]
        killmail_patterns = [
            zkillboard["killmail_url_regex"],
            zkillboard_post_esi["killmail_url_regex"],
            evetools["killmail_url_regex"],
            eve_kill["killmail_url_regex"],
        ]

        # Check if it's a link from one of the accepted kill boards
        if not any(re.match(pattern, killboard_link) for pattern in killboard_patterns):
            logger.debug(
                f"Killboard link does not match any accepted kill board patterns: {killboard_link}"
            )

            raise forms.ValidationError(
                message=_(
                    "Invalid link. Please use {zkillboard_base_url}, "
                    "{evetools_base_url} or {eve_kill_base_url}, or the external link "
                    "from your in-game kill report."
                ).format(
                    zkillboard_base_url=zkillboard["base_url"],
                    evetools_base_url=evetools["base_url"],
                    eve_kill_base_url=eve_kill["base_url"],
                )
            )

        # Check if it's an actual killmail
        if not any(re.match(pattern, killboard_link) for pattern in killmail_patterns):
            logger.debug(
                f"Killboard link does not match any accepted killmail patterns: {killboard_link}"
            )

            raise forms.ValidationError(
                message=_("Invalid link. Please post a link to a killmail.")
            )

        # Check if there is already an SRP request for this killmail
        try:
            killmail_id = SrpRequest.objects.get_killmail_id(
                killmail_link=killboard_link
            )
        except ValueError as e:
            raise forms.ValidationError(str(e))

        logger.debug(f"Extracted killmail ID: {killmail_id}")

        if SrpRequest.objects.filter(killmail_id=killmail_id).exists():
            logger.debug(
                f"SRP request already exists for killmail ID {killmail_id} and link {killboard_link}"
            )

            raise forms.ValidationError(
                message=_(
                    "There is already an SRP request for this killmail. "
                    "Please check if you got the right one."
                )
            )

        logger.debug(f"Killboard link validated: {killboard_link}")

        return killboard_link


class SrpRequestPayoutForm(forms.Form):
    """
    Form for changing the payout value of an SRP request.
    """

    value = forms.CharField(label=_("SRP payout value"), max_length=254, required=True)

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class SrpRequestRejectForm(ModelForm):
    """
    Form for rejecting an SRP request with a comment.
    """

    class Meta:
        """
        Meta options for the SrpRequestRejectForm.
        """

        model = RequestComment
        fields = ["comment"]
        help_texts = {
            "comment": _("Please provide the reason this SRP request is rejected."),
        }
        labels = {
            "comment": get_mandatory_form_label_text(text=_("Reject reason")),
        }
        widgets = {
            "comment": forms.Textarea(
                attrs={
                    "rows": 10,
                    "cols": 20,
                    "required": "required",
                }
            ),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class SrpRequestAcceptForm(ModelForm):
    """
    Form for accepting an SRP request with an optional comment.
    """

    class Meta:
        """
        Meta options for the SrpRequestAcceptForm.
        """

        model = RequestComment
        fields = ["comment"]
        help_texts = {
            "comment": _("Leave a comment for the requestor"),
        }
        labels = {
            "comment": _("Comment (optional)"),
        }
        widgets = {
            "comment": forms.Textarea(
                attrs={
                    "rows": 10,
                    "cols": 20,
                }
            ),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class SrpRequestAcceptRejectedForm(ModelForm):
    """
    Form for accepting a previously rejected SRP request with a comment.
    """

    class Meta:
        """
        Meta options for the SrpRequestAcceptRejectedForm.
        """

        model = RequestComment
        fields = ["comment"]
        help_texts = {
            "comment": _(
                "Please provide the reason why this former "
                "rejected SRP request is now accepted."
            ),
        }
        labels = {
            "comment": get_mandatory_form_label_text(text=_("Comment")),
        }
        widgets = {
            "comment": forms.Textarea(
                attrs={
                    "rows": 10,
                    "cols": 20,
                    "required": "required",
                }
            ),
        }

    def clean(self):
        """
        Clean all input from HTML tags and other nefarious things.

        :return: cleaned_data
        :rtype: dict
        """

        cleaned_data = super().clean()

        return sanitize_cleaned_data(cleaned_data)


class UserSettingsForm(ModelForm):
    """
    Form for managing user-specific settings.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        """
        Meta options for the UserSettingsForm.
        """

        model = UserSetting
        fields = ["disable_notifications", "ui_character"]
        labels = {
            "disable_notifications": _(
                "Disable notifications. "
                "(Auth and Discord, if a relevant module is installed)"
            ),
        }

    def __init__(self, *args, user=None, **kwargs):
        """
        Initialize the form.

        The UI character field is only shown to SRP managers, and only lists
        characters of the user that have a token with the required ESI scope.

        :param user: The user whose settings are edited.
        :type user: User | None
        """

        super().__init__(*args, **kwargs)

        if user is None or not (
            user.has_perm("aasrp.manage_srp")
            or user.has_perm("aasrp.manage_srp_requests")
        ):
            del self.fields["ui_character"]

            return

        self.fields["ui_character"].queryset = get_ui_characters_for_user(user=user)
        self.fields["ui_character"].empty_label = _("None")


class SettingAdminForm(forms.ModelForm):
    """
    Form for managing settings in the admin interface.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        """
        Meta options for the SettingAdminForm.
        """

        model = Setting
        fields = "__all__"
