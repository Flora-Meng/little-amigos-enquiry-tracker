from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from accounts.models import Location

from .forms import EXTRA_MENU_OPTIONS, TRIPLE_FRYER_CHOICES
from .models import (
    PartyBillItem, PartyIntakeLink, PartyMenuItem, PartySummary,
    voucher_food_unit_price,
)
from .lark import LarkAPIError, sync_summaries_to_lark
from .pdf import _numeric_quantity


def formset_data(prefix, rows):
    data = {
        f"{prefix}-TOTAL_FORMS": str(len(rows)),
        f"{prefix}-INITIAL_FORMS": "0",
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }
    for index, row in enumerate(rows):
        for key, value in row.items():
            data[f"{prefix}-{index}-{key}"] = value
    return data


class PartySummaryTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.flora = User.objects.get(email="flora@littleamigos.au")
        self.kiva = User.objects.get(email="southland@littleamigos.com")
        self.emma = User.objects.get(email="canberra@littleamigos.com")
        self.southland = Location.objects.get(code=Location.Code.SOUTHLAND)
        self.canberra = Location.objects.get(code=Location.Code.CANBERRA)
        self.base_data = {
            "location": str(self.southland.id),
            "party_date": "2026-09-05",
            "party_time": "5-8pm",
            "owner_name": "Rebecca Power",
            "owner_number": "0402 891 186",
            "food_ready": "5:30pm",
            "room_type": PartySummary.RoomType.DOUBLE,
            "kids_count": "12",
            "adults_count": "16",
            "deposit_method": "Card",
            "kids_name": "Ava",
            "gender": PartySummary.Gender.GIRL,
            "age": "5",
            "theme": "Rainbow",
            "balloon_color": "Pink and gold",
            "special_note": "Nut allergy",
            "deposit_amount": "500.00",
            "package_name": PartySummary.Package.DOUBLE_WEEKEND,
            "package_amount": "1299.00",
            "other_charges": "20.00",
        }

    def _post_data(self):
        data = dict(self.base_data)
        data.update(formset_data("adult", [
            {"quantity": "2 Jar", "item": "Drink"},
            {"quantity": "1 Jar", "item": "Water"},
        ]))
        data.update(formset_data("kids", [{"quantity": "12", "item": "Nuggets & Chips"}]))
        data.update(formset_data("extra", [{"quantity": "1", "item": "Fruit Platter", "amount": "75.50"}]))
        data.update(formset_data("bill", []))
        return data

    def test_grilled_lobster_price_is_388_for_all_locations(self):
        prices = dict(EXTRA_MENU_OPTIONS)
        self.assertEqual(prices["Grilled Lobster platter"], "388.00")
        self.assertEqual(
            voucher_food_unit_price("Grilled Lobster platter"),
            Decimal("388.00"),
        )

    def _create_summary(self, location=None, user=None):
        return PartySummary.objects.create(
            location=location or self.southland, party_date=timezone.localdate() + timedelta(days=30), party_time="5-8pm",
            owner_name="Rebecca Power", owner_number="0402 891 186", room_type=PartySummary.RoomType.DOUBLE,
            kids_count=12, adults_count=16, package_name=PartySummary.Package.DOUBLE_WEEKEND,
            package_amount=Decimal("1299.00"), deposit_amount=Decimal("500.00"), created_by=user or self.flora,
        )

    def _assert_create_redirects_to_edit(self, response):
        summary = PartySummary.objects.order_by("-created_at").first()
        self.assertIsNotNone(summary)
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        return summary

    def _customer_menu_data(self):
        return {
            "party_date": "2026-09-12",
            "party_time": "2:00pm-5:00pm",
            "owner_name": "Rebecca Power",
            "owner_number": "0402 891 186",
            "room_type": PartySummary.RoomType.DOUBLE,
            "kids_count": "12",
            "adults_count": "18",
            "dietary_requirements": "One child has a nut allergy",
            "food_ready_choice": "after_30",
            "kids_hot_0_selected": "on",
            "kids_hot_0_qty": "7",
            "kids_hot_3_selected": "on",
            "kids_hot_3_qty": "5",
            "kids_dessert_0_selected": "on",
            "kids_dessert_0_qty": "8",
            "kids_dessert_1_selected": "on",
            "kids_dessert_1_qty": "4",
            "adult_food_avoid": "No shellfish",
            "triple_fryer": "Mixed Fryer platter",
            "triple_pizza_0_qty": "1",
            "triple_pizza_1_qty": "1",
            "triple_pizza_2_qty": "1",
            "triple_pizza_3_qty": "1",
            "triple_salad": "Greek salad bowl",
            "triple_burger": "Mini burger platter 10pcs (Pork)",
            "triple_toast": "Smoked salmon toast 12pcs",
            "extra_12_selected": "on",
            "extra_12_qty": "2",
            "extra_34_selected": "on",
            "extra_34_qty": "3",
        }

    def _triple_customer_menu_data(self):
        data = self._customer_menu_data()
        data.update({
            "party_date": "2026-10-03",
            "party_time": "3:00pm-6:00pm",
            "owner_name": "Triple Customer",
            "owner_number": "0499 123 456",
            "room_type": PartySummary.RoomType.TRIPLE,
            "kids_count": "25",
            "adults_count": "30",
            "food_ready_choice": "earlier",
            "food_ready_time": "15:15",
            "kids_hot_0_qty": "15",
            "kids_hot_3_qty": "10",
            "kids_dessert_0_qty": "20",
            "kids_dessert_1_qty": "5",
            "triple_fryer": "Vege Fryer Platter",
            "triple_fryer_note": "No onion",
            "triple_fruit_note": "No kiwi",
            "triple_salad": "Greek salad bowl",
            "triple_salad_note": "Dressing on the side",
            "triple_burger": "Mini burger platter 10pcs (Pork)",
            "triple_burger_note": "No mustard",
            "triple_taco": "Taco platter 12pcs (Karaage chicken)",
            "triple_taco_note": "Mild sauce",
            "triple_pizza_0_qty": "2",
            "triple_pizza_1_qty": "1",
            "triple_pizza_2_qty": "1",
            "triple_pizza_3_qty": "0",
            "triple_pizza_note": "Cut into small slices",
            "triple_pasta": "Pesto pasta bowl without chicken",
            "triple_pasta_note": "No parmesan",
            "triple_toast": "Mushroom toast 12pcs (vegetarian)",
            "triple_toast_note": "",
            "triple_sushi": "Japanese sushi platter (assorted)",
            "triple_sushi_note": "No wasabi",
            "triple_drinks_note": "Mostly apple juice",
        })
        return data

    def test_login_is_required(self):
        response = self.client.get(reverse("party_summary_list"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('party_summary_list')}")

    def test_admin_can_create_summary_with_all_menu_sections_and_calculated_balance(self):
        self.client.force_login(self.flora)
        response = self.client.post(reverse("party_summary_create"), self._post_data())
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get(owner_name="Rebecca Power")
        self.assertEqual(summary.menu_items.filter(category="adult").count(), 2)
        self.assertEqual(summary.menu_items.filter(category="kids").count(), 1)
        self.assertEqual(summary.menu_items.filter(category="extra").count(), 1)
        self.assertEqual(summary.extra_food_total, Decimal("75.50"))
        self.assertEqual(summary.total_balance, Decimal("874.50"))

    def test_repeated_new_summary_submission_updates_one_record_instead_of_creating_two(self):
        self.client.force_login(self.flora)
        create_page = self.client.get(reverse("party_summary_create"))
        create_token = create_page.context["create_token"]
        data = self._post_data()
        data["create_token"] = str(create_token)

        first = self.client.post(reverse("party_summary_create"), data)
        summary = PartySummary.objects.get()
        self.assertRedirects(first, reverse("party_summary_edit", args=(summary.id,)))

        second = self.client.post(reverse("party_summary_create"), data)

        self.assertEqual(PartySummary.objects.count(), 1)
        self.assertRedirects(second, reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(create_page, 'name="create_token"')
        self.assertContains(create_page, "Saving…")

    def test_extra_food_uses_quantity_times_unit_price(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update(formset_data("extra", [
            {"quantity": "3", "item": "Pizza (Pepperoni)", "amount": "19.00"},
        ]))

        response = self.client.post(reverse("party_summary_create"), data)

        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get(owner_name="Rebecca Power")
        item = summary.menu_items.get(category=PartyMenuItem.Category.EXTRA)
        self.assertEqual(item.amount, Decimal("57.00"))
        self.assertEqual(summary.extra_food_total, Decimal("57.00"))
        self.assertEqual(summary.total_balance, Decimal("856.00"))

        response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertEqual(
            response.context["extra_formset"].forms[0].initial["amount"],
            Decimal("19.00"),
        )

    def test_custom_bill_items_are_saved_and_included_in_balance(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update(formset_data("bill", [
            {"name": "Extra entertainer", "amount": "120.00"},
            {"name": "Balloon upgrade", "amount": "35.50"},
        ]))
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get(owner_name="Rebecca Power")
        self.assertEqual(list(summary.bill_items.values_list("name", flat=True)), [
            "Extra entertainer", "Balloon upgrade",
        ])
        self.assertEqual(summary.custom_charges_total, Decimal("155.50"))
        self.assertEqual(summary.total_balance, Decimal("1030.00"))

    def test_negative_custom_bill_item_is_saved_as_discount(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update(formset_data("bill", [
            {"name": "Invoice prepaid", "amount": "-598.00"},
        ]))

        response = self.client.post(reverse("party_summary_create"), data)

        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get(owner_name="Rebecca Power")
        discount = summary.bill_items.get()
        self.assertEqual(discount.amount, Decimal("-598.00"))
        self.assertEqual(summary.custom_charges_total, Decimal("-598.00"))
        self.assertEqual(summary.total_balance, Decimal("276.50"))

    def test_deleted_custom_bill_item_is_not_recreated_on_save(self):
        summary = self._create_summary()
        PartyBillItem.objects.create(summary=summary, name="Balloon upgrade", amount="35.50")
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update(formset_data("bill", [
            {"name": "", "amount": "", "DELETE": "on"},
        ]))
        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data)
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        self.assertFalse(summary.bill_items.exists())

    def test_staff_summary_is_forced_to_their_location(self):
        self.client.force_login(self.kiva)
        data = self._post_data()
        data.pop("location")
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        self.assertEqual(PartySummary.objects.get().location, self.southland)

    def test_staff_only_sees_own_location_summaries(self):
        southland = self._create_summary()
        self._create_summary(location=self.canberra, user=self.emma).owner_name
        self.client.force_login(self.kiva)
        response = self.client.get(reverse("party_summary_list"))
        self.assertContains(response, southland.owner_name)
        self.assertEqual(len(response.context["summaries"]), 1)
        self.assertIn("invoice_file", response.context["summaries"][0].get_deferred_fields())
        self.assertIn("decoration_example", response.context["summaries"][0].get_deferred_fields())
        self.assertIn("decoration_reference", response.context["summaries"][0].get_deferred_fields())

    def test_search_matches_owner_phone_child_theme_and_location(self):
        summary = self._create_summary()
        summary.kids_name = "Ava"
        summary.theme = "Rainbow"
        summary.save()
        self.client.force_login(self.flora)
        for query in ("Rebecca", "891", "Ava", "Rainbow", "Southland"):
            with self.subTest(query=query):
                response = self.client.get(reverse("party_summary_list"), {"search": query})
                self.assertContains(response, "Rebecca Power")

    def test_party_summary_list_groups_by_week_then_southland_and_canberra(self):
        monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()))
        southland_first = self._create_summary()
        southland_first.party_date = monday + timedelta(days=1)
        southland_first.save(update_fields=("party_date",))
        southland_second = self._create_summary()
        southland_second.party_date = monday + timedelta(days=4)
        southland_second.save(update_fields=("party_date",))
        canberra = self._create_summary(location=self.canberra, user=self.emma)
        canberra.party_date = monday + timedelta(days=2)
        canberra.save(update_fields=("party_date",))
        self.client.force_login(self.flora)
        response = self.client.get(reverse("party_summary_list"))
        self.assertEqual(len(response.context["week_groups"]), 1)
        week = response.context["week_groups"][0]
        self.assertEqual(week["start"], monday)
        self.assertEqual([group["location"].code for group in week["locations"]], [
            Location.Code.SOUTHLAND, Location.Code.CANBERRA,
        ])
        self.assertEqual([len(group["summaries"]) for group in week["locations"]], [2, 1])

    def test_party_summary_list_only_pins_current_week_and_preserves_other_order(self):
        today = timezone.localdate()
        current_monday = today - timedelta(days=today.weekday())
        dates = (
            current_monday - timedelta(days=2),
            current_monday + timedelta(days=1),
            current_monday + timedelta(days=9),
            current_monday + timedelta(days=16),
        )
        for party_date in dates:
            summary = self._create_summary()
            summary.party_date = party_date
            summary.save(update_fields=("party_date",))

        self.client.force_login(self.flora)
        response = self.client.get(reverse("party_summary_list"))

        self.assertEqual(
            [week["start"] for week in response.context["week_groups"]],
            [
                current_monday,
                current_monday + timedelta(days=14),
                current_monday + timedelta(days=7),
                current_monday - timedelta(days=7),
            ],
        )
        self.assertTrue(response.context["week_groups"][0]["is_current_week"])
        self.assertContains(response, "This week")

    def test_weekly_location_pdf_has_one_page_per_party_and_respects_access(self):
        monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()))
        for offset in (1, 5):
            summary = self._create_summary()
            summary.party_date = monday + timedelta(days=offset)
            summary.save(update_fields=("party_date",))
        self._create_summary(location=self.canberra, user=self.emma)
        url = reverse("party_summary_weekly_pdf", args=(Location.Code.SOUTHLAND, monday.isoformat()))
        self.client.force_login(self.flora)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        pdf = b"".join(response.streaming_content)
        self.assertEqual(len(PdfReader(BytesIO(pdf)).pages), 2)
        self.client.force_login(self.emma)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_invoice_upload_actual_balance_and_notes_are_saved(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data["actual_balance"] = "321.45"
        data["invoice_notes"] = "Paid after the final guest count was confirmed."
        data["invoice_file_upload"] = SimpleUploadedFile(
            "invoice.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf",
        )

        response = self.client.post(reverse("party_summary_create"), data)

        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(summary.actual_balance, Decimal("321.45"))
        self.assertEqual(summary.invoice_notes, "Paid after the final guest count was confirmed.")
        self.assertEqual(summary.invoice_file_name, "invoice.pdf")
        self.assertEqual(summary.invoice_file_content_type, "application/pdf")
        self.assertTrue(summary.invoice_file)

    def test_invoice_summary_adds_finance_page_and_uploaded_pdf_without_changing_standard_pdf(self):
        summary = self._create_summary()
        uploaded = BytesIO()
        uploaded_writer = PdfWriter()
        uploaded_writer.add_blank_page(width=300, height=400)
        uploaded_writer.write(uploaded)
        summary.invoice_file = uploaded.getvalue()
        summary.invoice_file_name = "customer-invoice.pdf"
        summary.invoice_file_content_type = "application/pdf"
        summary.actual_balance = Decimal("799.50")
        summary.invoice_notes = "Final invoice approved by Flora."
        summary.save()
        self.client.force_login(self.flora)

        standard_response = self.client.get(reverse("party_summary_pdf", args=(summary.id,)))
        invoice_response = self.client.get(reverse("party_summary_invoice_pdf", args=(summary.id,)))

        standard_pdf = b"".join(standard_response.streaming_content)
        invoice_pdf = b"".join(invoice_response.streaming_content)
        self.assertEqual(len(PdfReader(BytesIO(standard_pdf)).pages), 1)
        self.assertEqual(len(PdfReader(BytesIO(invoice_pdf)).pages), 3)
        invoice_text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(invoice_pdf)).pages)
        self.assertIn("ACTUAL BALANCE", invoice_text)
        self.assertIn("$799.50", invoice_text)
        self.assertIn("TOTAL INVOICED", invoice_text)
        self.assertIn("$1,299.50", invoice_text)
        self.assertIn("Final invoice approved by Flora.", invoice_text)

    def test_weekly_invoice_summary_combines_each_party_and_respects_access(self):
        monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()))
        for offset in (1, 5):
            summary = self._create_summary()
            summary.party_date = monday + timedelta(days=offset)
            summary.actual_balance = Decimal("100.00")
            summary.save(update_fields=("party_date", "actual_balance"))
        url = reverse(
            "party_summary_weekly_invoice_pdf",
            args=(Location.Code.SOUTHLAND, monday.isoformat()),
        )
        self.client.force_login(self.flora)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        pdf = b"".join(response.streaming_content)
        reader = PdfReader(BytesIO(pdf))
        self.assertEqual(len(reader.pages), 5)
        totals_text = reader.pages[-1].extract_text() or ""
        self.assertIn("Weekly Invoice Summary", totals_text)
        self.assertIn("ACTUAL BALANCE", totals_text)
        self.assertIn("TOTAL INVOICED", totals_text)
        self.assertIn("WEEKLY TOTAL INVOICED", totals_text)
        self.assertIn("$1,200.00", totals_text)
        self.client.force_login(self.emma)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_date_range_filter_and_selected_invoice_summary(self):
        monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()))
        southland_summary = self._create_summary()
        southland_summary.party_date = monday + timedelta(days=1)
        southland_summary.save(update_fields=("party_date",))
        canberra_summary = self._create_summary(location=self.canberra, user=self.emma)
        canberra_summary.party_date = monday + timedelta(days=3)
        canberra_summary.save(update_fields=("party_date",))
        outside_summary = self._create_summary()
        outside_summary.party_date = monday + timedelta(days=8)
        outside_summary.save(update_fields=("party_date",))
        self.client.force_login(self.flora)

        filtered = self.client.get(
            reverse("party_summary_list"), {
                "date_from": monday.isoformat(),
                "date_to": (monday + timedelta(days=6)).isoformat(),
                "location": Location.Code.SOUTHLAND,
            },
        )

        self.assertEqual(filtered.context["result_count"], 1)
        self.assertContains(filtered, southland_summary.owner_name)
        self.assertNotContains(filtered, str(canberra_summary.id))
        self.assertNotContains(filtered, str(outside_summary.id))

        response = self.client.post(reverse("party_summary_bulk_action"), {
            "summary_ids": [str(southland_summary.id)],
            "action": "download_invoice",
        })
        self.assertEqual(response.status_code, 200)
        reader = PdfReader(BytesIO(b"".join(response.streaming_content)))
        self.assertEqual(len(reader.pages), 3)

    def test_admin_cannot_download_two_venues_in_one_invoice_pdf(self):
        southland_summary = self._create_summary()
        canberra_summary = self._create_summary(location=self.canberra, user=self.emma)
        self.client.force_login(self.flora)

        response = self.client.post(reverse("party_summary_bulk_action"), {
            "summary_ids": [str(southland_summary.id), str(canberra_summary.id)],
            "action": "download_invoice",
        }, follow=True)

        self.assertRedirects(response, reverse("party_summary_list"))
        self.assertContains(response, "one venue at a time")

    def test_bulk_action_cannot_include_another_locations_party_for_staff(self):
        southland_summary = self._create_summary(user=self.kiva)
        canberra_summary = self._create_summary(location=self.canberra, user=self.emma)
        self.client.force_login(self.kiva)

        response = self.client.post(reverse("party_summary_bulk_action"), {
            "summary_ids": [str(southland_summary.id), str(canberra_summary.id)],
            "action": "download_invoice",
        })

        self.assertEqual(response.status_code, 200)
        reader = PdfReader(BytesIO(b"".join(response.streaming_content)))
        self.assertEqual(len(reader.pages), 3)

    @patch("party_summaries.lark.sync_summaries_to_lark")
    def test_lark_bulk_upload_does_not_load_stored_files(self, sync_to_lark):
        summary = self._create_summary()
        summary.invoice_file = b"invoice-file"
        summary.decoration_example = b"decoration-image"
        summary.decoration_reference = b"reference-image"
        summary.save(update_fields=("invoice_file", "decoration_example", "decoration_reference"))
        sync_to_lark.return_value = {
            "uploaded": 1, "skipped": 0, "failed": 0, "errors": [],
        }
        self.client.force_login(self.flora)

        response = self.client.post(reverse("party_summary_bulk_action"), {
            "summary_ids": [str(summary.id)],
            "action": "upload_lark",
        })

        self.assertRedirects(response, reverse("party_summary_list"))
        uploaded_summary = sync_to_lark.call_args.args[0][0]
        self.assertIn("invoice_file", uploaded_summary.get_deferred_fields())
        self.assertIn("decoration_example", uploaded_summary.get_deferred_fields())
        self.assertIn("decoration_reference", uploaded_summary.get_deferred_fields())

    def test_selected_month_has_a_separate_invoice_totals_page_for_each_week(self):
        monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()))
        summaries = []
        for week_offset in range(4):
            summary = self._create_summary()
            summary.party_date = monday + timedelta(days=week_offset * 7 + 2)
            summary.actual_balance = Decimal("100.00")
            summary.save(update_fields=("party_date", "actual_balance"))
            summaries.append(summary)
        self.client.force_login(self.flora)

        response = self.client.post(reverse("party_summary_bulk_action"), {
            "summary_ids": [str(summary.id) for summary in summaries],
            "action": "download_invoice",
        })

        self.assertEqual(response.status_code, 200)
        reader = PdfReader(BytesIO(b"".join(response.streaming_content)))
        self.assertEqual(len(reader.pages), 12)
        weekly_totals_pages = [
            page for page in reader.pages
            if "Weekly Invoice Summary" in (page.extract_text() or "")
        ]
        self.assertEqual(len(weekly_totals_pages), 4)

    def test_lark_upload_uses_actual_balance_and_assigns_food_tags(self):
        class FakeLarkClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.created = {"orders": [], "food": []}

            def fields(self, table_id):
                names = (
                    ("Party ID", 1), ("Store", 3), ("Date", 5),
                    ("Owner Name", 1), ("Time", 1), ("Room Type", 3),
                    ("Deposit", 2), ("Balance", 2), ("Total", 2),
                ) if table_id == "orders" else (
                    ("Party ID", 1), ("Store", 3), ("Date", 5), ("Item", 1),
                    ("Note", 1), ("Qty", 2), ("Price", 2), ("Amount", 2), ("Tag", 3),
                )
                return [{"field_name": name, "type": field_type} for name, field_type in names]

            def create_records(self, table_id, records):
                self.created[table_id].extend(records)
                return [{"record_id": f"{table_id}-{index}"} for index, _ in enumerate(records)]

            def get_record(self, table_id, record_id):
                raise AssertionError("Party ID is writable in this test")

        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.room_type = PartySummary.RoomType.DOUBLE_LITE
        summary.actual_balance = Decimal("420.00")
        summary.deposit_amount = Decimal("500.00")
        summary.save()
        for name, amount in (("Fryer", "88.00"), ("Sandwiches", "65.00"), ("Pizza", "19.00"), ("Chips", "38.00"), ("Water", "0.00")):
            PartyMenuItem.objects.create(
                summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity="1", item=name, amount=Decimal(amount),
            )
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.EXTRA,
            quantity="1", item="Complimentary fruit", amount=Decimal("0.00"),
        )
        client = FakeLarkClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(client.created["orders"][0]["Balance"], 420.0)
        self.assertEqual(client.created["orders"][0]["Total"], 920.0)
        tags = {record["Item"]: record["Tag"] for record in client.created["food"]}
        self.assertEqual(tags["Water"], "Package")
        self.assertEqual(tags["Complimentary fruit"], "Free")
        self.assertEqual(tags["Fryer"], "Package")
        self.assertEqual(tags["Sandwiches"], "Package")
        self.assertEqual(tags["Pizza"], "Package")
        self.assertEqual(tags["Chips"], "Extra")
        summary.refresh_from_db()
        self.assertTrue(summary.lark_synced_at)

        repeated = sync_summaries_to_lark([summary], client=client)
        self.assertEqual(repeated["skipped"], 1)
        self.assertEqual(len(client.created["orders"]), 1)

    def test_lark_upload_reads_formula_party_id_before_creating_food(self):
        class FormulaPartyIdClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.food_records = []

            def fields(self, table_id):
                if table_id == "orders":
                    return [
                        {"field_name": "Party ID", "type": 20},
                        {"field_name": "Owner Name", "type": 1},
                    ]
                return [
                    {"field_name": "Party ID", "type": 1},
                    {"field_name": "Item", "type": 1},
                    {"field_name": "Tag", "type": 3},
                ]

            def create_records(self, table_id, records):
                if table_id == "food":
                    self.food_records.extend(records)
                return [{"record_id": "rec-order-1"}]

            def get_record(self, table_id, record_id):
                return {"fields": {"Party ID": "S-D2611030"}}

        summary = self._create_summary()
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.KIDS,
            quantity="10", item="Nuggets", amount=Decimal("0.00"),
        )
        client = FormulaPartyIdClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(client.food_records[0]["Party ID"], "S-D2611030")
        summary.refresh_from_db()
        self.assertEqual(summary.lark_party_id, "S-D2611030")

    def test_lark_upload_recreates_deleted_order_record_before_food(self):
        class DeletedOrderClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.created = {"orders": [], "food": []}

            def fields(self, table_id):
                if table_id == "orders":
                    return [
                        {"field_name": "Party ID", "type": 20},
                        {"field_name": "Owner Name", "type": 1},
                    ]
                return [
                    {"field_name": "Party ID", "type": 1},
                    {"field_name": "Item", "type": 1},
                ]

            def get_record(self, table_id, record_id):
                if record_id == "deleted-order-record":
                    raise LarkAPIError(
                        "Lark error 1254043: RecordIdNotFound", code=1254043,
                    )
                return {"fields": {"Party ID": "C-D2610040"}}

            def create_records(self, table_id, records):
                self.created[table_id].extend(records)
                return [{"record_id": "replacement-order-record"}]

        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.lark_order_record_id = "deleted-order-record"
        summary.lark_party_id = "C-D2610040"
        summary.lark_sync_error = "Lark error 1254043: RecordIdNotFound"
        summary.save()
        PartyMenuItem.objects.create(
            summary=summary,
            category=PartyMenuItem.Category.KIDS,
            quantity="18",
            item="Nuggets & Chips",
        )
        client = DeletedOrderClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(len(client.created["orders"]), 1)
        self.assertEqual(len(client.created["food"]), 1)
        summary.refresh_from_db()
        self.assertEqual(summary.lark_order_record_id, "replacement-order-record")
        self.assertEqual(summary.lark_party_id, "C-D2610040")
        self.assertEqual(summary.lark_sync_error, "")
        self.assertIsNotNone(summary.lark_synced_at)

    def test_lark_upload_converts_text_fields_and_skips_link_fields(self):
        class MixedFieldClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.created = {"orders": [], "food": []}

            def fields(self, table_id):
                if table_id == "orders":
                    return [
                        {"field_name": "Party ID", "type": 1},
                        {"field_name": "Owner Name", "type": 1},
                        {"field_name": "Deposit", "type": 1},
                        {"field_name": "Deposit Method", "type": 18},
                        {"field_name": "Location", "type": 18},
                    ]
                return [
                    {"field_name": "Party ID", "type": 1},
                    {"field_name": "Item", "type": 1},
                    {"field_name": "Qty", "type": 1},
                ]

            def create_records(self, table_id, records):
                self.created[table_id].extend(records)
                return [{"record_id": f"{table_id}-1"}]

            def get_record(self, table_id, record_id):
                raise AssertionError("Party ID is writable in this test")

        summary = self._create_summary()
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.KIDS,
            quantity="10", item="Nuggets", amount=Decimal("0.00"),
        )
        client = MixedFieldClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        order = client.created["orders"][0]
        self.assertEqual(order["Deposit"], str(float(summary.deposit_amount)))
        self.assertNotIn("Deposit Method", order)
        self.assertNotIn("Location", order)
        self.assertEqual(client.created["food"][0]["Qty"], "10.0")

    def test_lark_upload_links_food_to_menu_and_writes_package_to_note(self):
        class LinkedMenuClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.created = {"orders": [], "food": []}

            def fields(self, table_id):
                fields = {
                    "orders": [
                        {"field_name": "Party ID", "type": 20},
                        {"field_name": "Owner Name", "type": 1},
                    ],
                    "food": [
                        {"field_name": "Party ID", "type": 1},
                        {"field_name": "Item", "type": 18},
                        {"field_name": "Note", "type": 3},
                        {"field_name": "Qty", "type": 2},
                    ],
                    "menu": [
                        {"field_name": "Item", "type": 1, "is_primary": True},
                        {"field_name": "Store", "type": 3},
                    ],
                }
                return fields[table_id]

            def tables(self):
                return [{"name": "Menu", "table_id": "menu"}]

            def records(self, table_id):
                return [{
                    "record_id": "rec-menu-nuggets",
                    "fields": {"Item": "Nuggets", "Store": "Southland"},
                }]

            def create_records(self, table_id, records):
                self.created[table_id].extend(records)
                return [{"record_id": "rec-order-1"}]

            def get_record(self, table_id, record_id):
                return {"fields": {"Party ID": "S-D2611030"}}

        summary = self._create_summary()
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.KIDS,
            quantity="10", item="Nuggets", amount=Decimal("0.00"),
        )
        client = LinkedMenuClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        food = client.created["food"][0]
        self.assertEqual(food["Party ID"], "S-D2611030")
        self.assertEqual(food["Item"], ["rec-menu-nuggets"])
        self.assertEqual(food["Note"], "Package")

    def test_lark_upload_maps_workspace_food_names_to_lark_menu_names(self):
        class AliasedMenuClient:
            order_table_id = "orders"
            food_table_id = "food"

            def __init__(self):
                self.created = {"orders": [], "food": []}

            def fields(self, table_id):
                fields = {
                    "orders": [
                        {"field_name": "Party ID", "type": 20},
                        {"field_name": "Owner Name", "type": 1},
                    ],
                    "food": [
                        {"field_name": "Party ID", "type": 1},
                        {"field_name": "Item", "type": 18},
                        {"field_name": "Note", "type": 3},
                    ],
                    "menu": [
                        {"field_name": "Item", "type": 1, "is_primary": True},
                    ],
                }
                return fields[table_id]

            def tables(self):
                return [{"name": "Menu", "table_id": "menu"}]

            def records(self, table_id):
                names = (
                    "Mixed fryer platter (assorted)", "Fruit Platter",
                    "Pizza (Margherita)", "Jug of Drink", "Drink", "Kid Juice",
                )
                return [
                    {"record_id": f"menu-{index}", "fields": {"Item": name}}
                    for index, name in enumerate(names)
                ]

            def create_records(self, table_id, records):
                self.created[table_id].extend(records)
                return [{"record_id": "rec-order-1"}]

            def get_record(self, table_id, record_id):
                return {"fields": {"Party ID": "S-D2611030"}}

        summary = self._create_summary()
        workspace_names = (
            "Mixed Fryer platter", "Seasonal fruit platter",
            "Pizza (Margherita, 10-inch)", "Soft drinks / juice",
            "Refillable water", "Kids' size drink",
        )
        for position, name in enumerate(workspace_names):
            PartyMenuItem.objects.create(
                summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity="1", item=name, position=position,
            )
        client = AliasedMenuClient()

        result = sync_summaries_to_lark([summary], client=client)

        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(
            [record["Item"] for record in client.created["food"]],
            [[f"menu-{index}"] for index in range(len(workspace_names))],
        )

    def test_confirmation_email_is_generated_from_current_summary(self):
        summary = self._create_summary()
        summary.kids_name = "Indiana"
        summary.age = "4"
        summary.theme = "Princess"
        summary.balloon_color = "Pink and gold"
        summary.food_ready = "1:30pm"
        summary.dietary_requirements = "No pineapple"
        summary.special_note = "Place the kids food in the middle of the table."
        summary.rsvp_information = "RSVP details must not appear in this email"
        summary.save()
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.ADULT,
            quantity="2 pizzas (10-inch)", item="Pizza (Margherita)", notes="Cut into small slices",
        )
        PartyMenuItem.objects.create(
            summary=summary, category=PartyMenuItem.Category.KIDS,
            quantity="12", item="Nuggets & Chips",
        )
        PartyBillItem.objects.create(summary=summary, name="Balloon upgrade", amount="35.50")
        self.client.force_login(self.flora)

        response = self.client.get(reverse("party_summary_confirmation_email", args=(summary.id,)))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hi Rebecca Power,")
        self.assertContains(response, "Indiana")
        self.assertContains(response, "2 × Pizza (Margherita)")
        self.assertContains(response, "Cut into small slices")
        self.assertContains(response, "12 × Nuggets &amp; Chips")
        self.assertContains(response, "No pineapple")
        self.assertContains(response, "Balloon upgrade")
        self.assertContains(response, "Copy email")
        self.assertNotContains(response, "RSVP details must not appear in this email")

    def test_confirmation_email_respects_staff_location_access(self):
        canberra_summary = self._create_summary(location=self.canberra, user=self.emma)
        self.client.force_login(self.kiva)
        response = self.client.get(
            reverse("party_summary_confirmation_email", args=(canberra_summary.id,))
        )
        self.assertEqual(response.status_code, 404)

    def test_admin_can_create_private_customer_intake_link(self):
        self.client.force_login(self.flora)
        response = self.client.post(reverse("party_intake_links"), {
            "location": str(self.southland.id),
            "owner_name": "Beleni",
            "owner_number": "0430 990 265",
            "room_type": PartySummary.RoomType.TRIPLE,
        })
        self.assertRedirects(response, reverse("party_intake_links"))
        intake = PartyIntakeLink.objects.get()
        self.assertEqual(intake.location, self.southland)
        self.assertEqual(intake.owner_name, "Beleni")
        self.assertEqual(intake.room_type, PartySummary.RoomType.TRIPLE)
        self.assertEqual(intake.created_by, self.flora)
        page = self.client.get(reverse("party_intake_links"))
        self.assertContains(page, reverse("customer_party_intake", args=(intake.token,)))
        self.assertContains(page, "Waiting for customer")

    def test_staff_intake_link_is_forced_to_their_location(self):
        self.client.force_login(self.kiva)
        response = self.client.post(reverse("party_intake_links"), {
            "owner_name": "Southland Customer",
            "owner_number": "0400 000 000",
            "room_type": PartySummary.RoomType.DOUBLE,
        })
        self.assertRedirects(response, reverse("party_intake_links"))
        intake = PartyIntakeLink.objects.get()
        self.assertEqual(intake.location, self.southland)
        self.assertEqual(intake.room_type, PartySummary.RoomType.DOUBLE)

    def test_customer_intake_creates_then_updates_one_party_summary(self):
        intake = PartyIntakeLink.objects.create(
            location=self.southland,
            owner_name="Beleni",
            owner_number="0430 990 265",
            owner_email="beleni@example.com",
            room_type=PartySummary.RoomType.TRIPLE,
            created_by=self.flora,
        )
        url = reverse("customer_party_intake", args=(intake.token,))
        first_response = self.client.post(url, {
            "party_date": "2026-11-07",
            "party_time": "1:00pm–3:00pm",
            "room_type": "Triple room",
            "theme": "Princess",
            "kids_name": "Indiana",
            "gender": PartySummary.Gender.GIRL,
            "age": "4",
            "rsvp_information": "RSVP to Beleni by 20 October",
        })
        self.assertRedirects(first_response, reverse("customer_party_intake_thanks", args=(intake.token,)))
        intake.refresh_from_db()
        summary = intake.summary
        self.assertIsNotNone(intake.submitted_at)
        self.assertEqual(summary.owner_name, "Beleni")
        self.assertEqual(summary.location, self.southland)
        self.assertEqual(summary.theme, "Princess")
        self.assertEqual(summary.kids_name, "Indiana")
        self.assertEqual(summary.gender, PartySummary.Gender.GIRL)
        self.assertEqual(summary.rsvp_information, "RSVP to Beleni by 20 October")
        self.assertEqual(summary.room_type, PartySummary.RoomType.TRIPLE)
        self.assertEqual(summary.package_name, PartySummary.Package.CUSTOM)

        second_response = self.client.post(url, {
            "party_date": "2026-11-08",
            "party_time": "2:00pm–4:00pm",
            "theme": "Frozen",
            "kids_name": "Indiana",
            "gender": PartySummary.Gender.OTHER,
            "age": "5",
            "rsvp_information": "RSVP to Beleni by 21 October",
        })
        self.assertEqual(second_response.status_code, 302)
        intake.refresh_from_db()
        self.assertEqual(PartySummary.objects.count(), 1)
        self.assertEqual(intake.summary_id, summary.id)
        summary.refresh_from_db()
        self.assertEqual(summary.party_date.isoformat(), "2026-11-08")
        self.assertEqual(summary.theme, "Frozen")
        self.assertEqual(summary.gender, PartySummary.Gender.OTHER)
        self.assertEqual(summary.age, "5")

    def test_customer_intake_post_does_not_lock_across_nullable_summary_join(self):
        intake = PartyIntakeLink.objects.create(
            location=self.canberra,
            owner_name="First submission",
            owner_number="",
            owner_email="first@example.com",
            created_by=self.flora,
        )
        url = reverse("customer_party_intake", args=(intake.token,))

        with CaptureQueriesContext(connection) as queries:
            response = self.client.post(url, {
                "party_date": "2026-12-06",
                "party_time": "1:00pm–3:00pm",
                "theme": "Bluey",
                "kids_name": "Alex",
                "gender": PartySummary.Gender.BOY,
                "age": "5",
                "rsvp_information": "RSVP by 20 November",
            })

        intake_select = next(
            query["sql"] for query in queries.captured_queries
            if 'FROM "party_intake_links"' in query["sql"]
        )
        self.assertNotIn('JOIN "party_summaries"', intake_select)
        self.assertNotIn('JOIN "enquiries"', intake_select)

        self.assertRedirects(
            response, reverse("customer_party_intake_thanks", args=(intake.token,)),
        )
        intake.refresh_from_db()
        self.assertIsNotNone(intake.summary_id)
        self.assertEqual(intake.summary.location, self.canberra)

    def test_customer_submission_creates_e_invitation_task_until_marked_complete(self):
        intake = PartyIntakeLink.objects.create(
            location=self.southland,
            owner_name="Invitation Customer",
            owner_number="0400 111 222",
            created_by=self.flora,
        )
        customer_url = reverse("customer_party_intake", args=(intake.token,))
        customer_data = {
            "party_date": "2026-12-12",
            "party_time": "1:00pm–3:00pm",
            "theme": "Bluey",
            "kids_name": "Alex",
            "gender": PartySummary.Gender.BOY,
            "age": "5",
            "rsvp_information": "RSVP by 20 November",
        }
        self.client.post(customer_url, customer_data)
        intake.refresh_from_db()
        self.assertTrue(intake.e_invitation_required)

        self.client.force_login(self.flora)
        list_response = self.client.get(reverse("party_summary_list"))
        self.assertContains(list_response, "E-invitations to create")
        self.assertContains(list_response, "Invitation Customer")
        self.assertContains(list_response, "Mark e-invitation complete")

        complete_response = self.client.post(
            reverse("party_intake_complete_e_invitation", args=(intake.id,)),
            {"next": "party_summaries"},
        )
        self.assertRedirects(complete_response, reverse("party_summary_list"))
        intake.refresh_from_db()
        self.assertFalse(intake.e_invitation_required)
        self.assertEqual(intake.e_invitation_completed_by, self.flora)
        self.assertIsNotNone(intake.e_invitation_completed_at)

        # If the customer changes the form later, the invitation needs review again.
        customer_data["theme"] = "Frozen"
        self.client.post(customer_url, customer_data)
        intake.refresh_from_db()
        self.assertTrue(intake.e_invitation_required)
        self.assertIsNone(intake.e_invitation_completed_by)

    def test_staff_cannot_complete_e_invitation_for_another_location(self):
        intake = PartyIntakeLink.objects.create(
            location=self.canberra,
            owner_name="Canberra Customer",
            submitted_at=timezone.now(),
            created_by=self.flora,
        )
        self.client.force_login(self.kiva)
        response = self.client.post(
            reverse("party_intake_complete_e_invitation", args=(intake.id,)),
        )
        self.assertEqual(response.status_code, 404)
        intake.refresh_from_db()
        self.assertTrue(intake.e_invitation_required)

    def test_staff_only_sees_intake_links_for_own_location(self):
        southland_link = PartyIntakeLink.objects.create(
            location=self.southland, owner_name="Southland Customer", created_by=self.flora,
        )
        PartyIntakeLink.objects.create(
            location=self.canberra, owner_name="Canberra Customer", created_by=self.flora,
        )
        self.client.force_login(self.kiva)
        response = self.client.get(reverse("party_intake_links"))
        self.assertContains(response, southland_link.owner_name)
        self.assertNotContains(response, "Canberra Customer")

    def test_visible_summary_can_be_updated_and_deleted(self):
        summary = self._create_summary()
        self.client.force_login(self.flora)
        data = self._post_data()
        data["owner_name"] = "Rebecca Updated"
        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data, follow=True)
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(response, "Party summary saved successfully.")
        summary.refresh_from_db()
        self.assertEqual(summary.owner_name, "Rebecca Updated")
        response = self.client.post(reverse("party_summary_delete", args=(summary.id,)))
        self.assertRedirects(response, reverse("party_summary_list"))
        self.assertFalse(PartySummary.objects.filter(id=summary.id).exists())

    def test_menu_notes_expand_and_drag_order_is_saved(self):
        summary = self._create_summary()
        self.client.force_login(self.flora)
        long_note = "No prawn. No fish. Replace both with extra vegetarian items and keep them separate."
        data = self._post_data()
        data.update(formset_data("adult", [
            {"quantity": "1", "item": "First platter", "notes": long_note, "ORDER": "2"},
            {"quantity": "1", "item": "Second platter", "notes": "Serve first", "ORDER": "1"},
        ]))

        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data)

        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        self.assertEqual(
            list(summary.menu_items.filter(category=PartyMenuItem.Category.ADULT).values_list("item", flat=True)),
            ["Second platter", "First platter"],
        )
        self.assertEqual(summary.menu_items.get(item="First platter").notes, long_note)
        edit_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(edit_response, 'textarea name="adult-0-notes"', html=False)
        self.assertContains(edit_response, "menu-drag-handle")

    def test_admin_can_toggle_confirmation_and_list_shows_status(self):
        summary = self._create_summary()
        self.client.force_login(self.flora)
        list_response = self.client.get(reverse("party_summary_list"))
        self.assertNotContains(list_response, ">✓ Confirmed<", html=False)
        self.assertNotContains(list_response, ">Delete<", html=False)

        response = self.client.post(reverse("party_summary_toggle_confirmed", args=(summary.id,)))
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        summary.refresh_from_db()
        self.assertTrue(summary.confirmed)
        list_response = self.client.get(reverse("party_summary_list"))
        self.assertContains(list_response, "✓ Confirmed")

    def test_staff_can_see_confirmation_but_cannot_change_it(self):
        summary = self._create_summary()
        summary.confirmed = True
        summary.save(update_fields=("confirmed",))
        self.client.force_login(self.kiva)

        edit_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(edit_response, "✓ Confirmed")
        self.assertNotContains(edit_response, "Mark confirmed")
        self.assertNotContains(edit_response, "party-summaries/%s/toggle-confirmed" % summary.id)

        toggle_response = self.client.post(reverse("party_summary_toggle_confirmed", args=(summary.id,)))
        self.assertEqual(toggle_response.status_code, 404)
        summary.refresh_from_db()
        self.assertTrue(summary.confirmed)

        summary.confirmed = False
        summary.save(update_fields=("confirmed",))
        edit_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(edit_response, "Not confirmed")
        list_response = self.client.get(reverse("party_summary_list"))
        self.assertContains(list_response, "Not confirmed")

    def test_staff_cannot_open_other_location_summary(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        self.client.force_login(self.kiva)
        response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertEqual(response.status_code, 404)

    def test_package_price_is_filled_when_zero_is_submitted(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data["package_amount"] = "0"
        self.client.post(reverse("party_summary_create"), data)
        self.assertEqual(PartySummary.objects.get().package_amount, Decimal("1299.00"))

    def test_southland_package_choices_and_prices_are_location_specific(self):
        self.client.force_login(self.kiva)
        response = self.client.get(reverse("party_summary_create"))
        choices = dict(response.context["form"].fields["package_name"].choices)
        self.assertEqual(choices[PartySummary.Package.SINGLE_WEEKDAY], "Single Weekday $699")
        self.assertEqual(choices[PartySummary.Package.PRIVATE_WEEKEND], "Private Weekend $2,999")
        self.assertNotIn(PartySummary.Package.CLASSIC_WEEKDAY, choices)
        self.assertNotIn(PartySummary.Package.PRIVATE_WEEKDAY_2HOUR, choices)

    def test_canberra_package_choices_and_prices_are_location_specific(self):
        self.client.force_login(self.emma)
        response = self.client.get(reverse("party_summary_create"))
        choices = dict(response.context["form"].fields["package_name"].choices)
        self.assertEqual(choices[PartySummary.Package.CLASSIC_WEEKDAY], "Classic Weekday $599")
        self.assertEqual(choices[PartySummary.Package.DOUBLE_LITE_WEEKDAY], "Double Lite Weekday $1,099")
        self.assertEqual(choices[PartySummary.Package.DOUBLE_LITE_WEEKEND], "Double Lite Weekend $1,299")
        self.assertEqual(choices[PartySummary.Package.DOUBLE_WEEKDAY], "Double Weekday $1,280")
        self.assertEqual(choices[PartySummary.Package.DOUBLE_WEEKEND], "Double Weekend $1,580")
        self.assertEqual(choices[PartySummary.Package.PRIVATE_WEEKEND_3HOUR], "Private Weekend 3 hour $2,699")
        self.assertNotIn(PartySummary.Package.TRIPLE_WEEKDAY, choices)
        room_values = [value for value, _label in response.context["form"].fields["room_type"].choices]
        room_labels = dict(response.context["form"].fields["room_type"].choices)
        self.assertEqual(room_labels[PartySummary.RoomType.SINGLE], "Single room")
        self.assertEqual(room_labels[PartySummary.RoomType.SINGLE_VOUCHER], "Single (voucher)")
        self.assertEqual(room_values, [
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.SINGLE_VOUCHER,
            PartySummary.RoomType.DOUBLE_LITE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.PRIVATE_2HOUR,
            PartySummary.RoomType.PRIVATE_3HOUR,
        ])

    def test_canberra_package_price_is_filled_from_canberra_catalog(self):
        self.client.force_login(self.emma)
        data = self._post_data()
        data.pop("location")
        data["package_name"] = PartySummary.Package.DOUBLE_LITE_WEEKDAY
        data["package_amount"] = "0"
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(summary.location, self.canberra)
        self.assertEqual(summary.package_amount, Decimal("1099.00"))

    def test_canberra_double_room_uses_full_double_price(self):
        self.client.force_login(self.emma)
        data = self._post_data()
        data.pop("location")
        data["package_name"] = PartySummary.Package.DOUBLE_WEEKDAY
        data["package_amount"] = "0"
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        self.assertEqual(PartySummary.objects.get().package_amount, Decimal("1280.00"))

    def test_refillable_water_notes_are_cleared_but_soft_drink_notes_are_kept(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update(formset_data("adult", [
            {"quantity": "8 jugs", "item": "Soft drinks / juice", "notes": "2 Coke, 2 Sprite"},
            {"quantity": "1 jug", "item": "Refillable water", "notes": "Should be removed"},
        ]))
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(summary.menu_items.get(item="Soft drinks / juice").notes, "2 Coke, 2 Sprite")
        self.assertEqual(summary.menu_items.get(item="Refillable water").notes, "")

    def test_summary_can_be_created_before_guest_counts_and_billing_are_known(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        for name in ("kids_count", "adults_count", "deposit_amount", "package_name", "package_amount"):
            data[name] = ""
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(summary.kids_count, 0)
        self.assertEqual(summary.package_name, PartySummary.Package.CUSTOM)
        self.assertEqual(summary.package_display_name, "Custom")
        self.assertEqual(summary.package_amount, Decimal("0.00"))

    def test_custom_package_name_is_saved_and_used_in_customer_documents(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update({
            "package_name": PartySummary.Package.CUSTOM,
            "custom_package_name": "Mini Party",
            "package_amount": "650.00",
        })
        response = self.client.post(reverse("party_summary_create"), data)
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(summary.package_display_name, "Mini Party")
        email_response = self.client.get(reverse("party_summary_confirmation_email", args=(summary.id,)))
        self.assertContains(email_response, "Mini Party")

    def test_non_custom_package_clears_old_custom_name(self):
        summary = self._create_summary()
        summary.custom_package_name = "Old custom name"
        summary.save(update_fields=("custom_package_name",))
        self.client.force_login(self.flora)
        data = self._post_data()
        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data)
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        summary.refresh_from_db()
        self.assertEqual(summary.custom_package_name, "")

    def test_save_errors_are_shown_at_the_top_of_the_form(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data["owner_name"] = ""
        response = self.client.post(reverse("party_summary_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Party summary was not saved")
        self.assertContains(response, "Owner name")

    def test_decoration_example_is_saved_and_only_visible_to_authorised_location(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        image = SimpleUploadedFile("rainbow.png", b"fake-png-content", content_type="image/png")
        response = self.client.post(reverse("party_summary_create"), {**data, "decoration_example_upload": image})
        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(bytes(summary.decoration_example), b"fake-png-content")
        response = self.client.get(reverse("party_summary_decoration", args=(summary.id,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"fake-png-content")
        self.client.force_login(self.emma)
        response = self.client.get(reverse("party_summary_decoration", args=(summary.id,)))
        self.assertEqual(response.status_code, 404)

    def test_decoration_reference_is_separate_from_theme_library_photo(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        reference = SimpleUploadedFile("requested-setup.png", b"reference-image", content_type="image/png")
        library_photo = SimpleUploadedFile("finished-party.png", b"library-image", content_type="image/png")

        response = self.client.post(reverse("party_summary_create"), {
            **data,
            "decoration_reference_upload": reference,
            "decoration_example_upload": library_photo,
        })

        self._assert_create_redirects_to_edit(response)
        summary = PartySummary.objects.get()
        self.assertEqual(bytes(summary.decoration_reference), b"reference-image")
        self.assertEqual(bytes(summary.decoration_example), b"library-image")
        response = self.client.get(reverse("party_summary_decoration_reference", args=(summary.id,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"reference-image")

        edit_page = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(edit_page, "Decoration example")
        self.assertContains(edit_page, "does not enter the Theme photo library")
        self.assertContains(edit_page, "finished party setup photo after the party")

    def test_pdf_download_is_single_page_and_scoped_to_visible_summaries(self):
        summary = self._create_summary()
        for position in range(20):
            PartyMenuItem.objects.create(summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity="1", item=f"Menu item {position}", position=position)
        self.client.force_login(self.flora)
        response = self.client.get(reverse("party_summary_pdf", args=(summary.id,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        pdf = b"".join(response.streaming_content)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn(b"/Count 1", pdf)
        self.client.force_login(self.emma)
        self.assertEqual(self.client.get(reverse("party_summary_pdf", args=(summary.id,))).status_code, 404)

    def test_pdf_embeds_fonts_for_chinese_and_emoji(self):
        summary = self._create_summary()
        summary.owner_name = "小明 🎂"
        summary.dietary_requirements = "不要花生 🥜"
        summary.save(update_fields=("owner_name", "dietary_requirements"))
        self.client.force_login(self.flora)
        response = self.client.get(reverse("party_summary_pdf", args=(summary.id,)))
        pdf = b"".join(response.streaming_content)
        self.assertIn(b"NotoSansSC", pdf)
        self.assertIn(b"NotoEmoji", pdf)

    def test_pdf_adult_menu_quantities_only_show_the_number(self):
        self.assertEqual(_numeric_quantity("1 platter"), "1")
        self.assertEqual(_numeric_quantity("1 bowl"), "1")
        self.assertEqual(_numeric_quantity("4 pizzas"), "4")
        self.assertEqual(_numeric_quantity("6 jugs"), "6")

    def test_save_and_download_action_redirects_to_pdf(self):
        self.client.force_login(self.flora)
        data = self._post_data()
        data["action"] = "download"
        response = self.client.post(reverse("party_summary_create"), data)
        summary = PartySummary.objects.get()
        self.assertRedirects(response, reverse("party_summary_pdf", args=(summary.id,)), fetch_redirect_response=False)

    def test_customer_menu_link_is_public_and_shown_on_staff_form(self):
        summary = self._create_summary()
        summary.kids_name = "Ava"
        summary.age = "6"
        summary.save(update_fields=("kids_name", "age"))
        public_url = reverse("customer_menu", args=(summary.customer_menu_token,))
        response = self.client.get(public_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose food for your party")
        self.assertContains(response, "little-amigos-characters-stacked.png")
        self.assertContains(response, "Little Amigos characters")
        self.assertContains(response, "Rebecca Power")
        self.assertNotContains(response, "Birthday child")
        self.assertNotContains(response, "Turning age")
        self.assertContains(response, "Party date")
        self.assertContains(response, date_format(summary.party_date, "l, j F Y"))
        self.assertContains(response, "Party time")
        self.assertContains(response, "Adults food")
        self.assertNotContains(response, "Southland Triple adults' menu")
        self.assertContains(response, "Menu dietary legend")
        self.assertContains(response, "Kid spaghetti")
        self.assertNotContains(response, "Pesto Pello")
        self.assertNotContains(response, "<h3>Dessert</h3>", html=False)
        self.assertNotContains(response, 'name="kids_dessert_0_selected"', html=False)
        self.assertContains(response, 'aria-label="Popular"')
        self.assertContains(response, 'name="triple_fryer"', count=len(TRIPLE_FRYER_CHOICES))
        self.assertContains(response, "Pick one flavour")
        self.assertContains(response, "Taco platter 12pcs (Karaage chicken)")
        self.assertContains(response, "Pizza flavours")
        self.assertContains(response, "Sushi platter")
        self.assertContains(response, "Mini burger platter 10pcs (Pork)")
        self.assertContains(response, "Pesto pasta bowl without chicken")
        self.assertContains(response, "Japanese sushi platter (assorted)")
        self.assertContains(response, "Platters to share")
        self.assertContains(response, "Salad and pasta bowls")
        self.assertContains(response, "Fryer trays")
        room_values = [value for value, _label in response.context["form"].fields["room_type"].choices]
        self.assertEqual(room_values, [
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.TRIPLE,
            PartySummary.RoomType.PRIVATE,
        ])
        self.assertIn(PartySummary.RoomType.TRIPLE, room_values)
        self.assertContains(response, "Essential (single room)")
        self.assertContains(response, "Signature (double room)")
        self.assertContains(response, "Ultimate (triple room)")
        self.assertContains(response, "Private (whole venue hire)")
        self.assertContains(response, "kids +")
        self.assertContains(response, "adults are included in this package")
        self.assertContains(response, "an extra charge will apply")

        self.client.force_login(self.flora)
        response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(response, public_url)
        self.assertContains(response, "Awaiting customer submission")

    def test_canberra_customer_link_offers_only_canberra_room_types(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        response = self.client.get(reverse("customer_menu", args=(summary.customer_menu_token,)))
        room_values = [value for value, _label in response.context["form"].fields["room_type"].choices]
        self.assertEqual(room_values, [
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.SINGLE_VOUCHER,
            PartySummary.RoomType.DOUBLE_LITE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.PRIVATE_2HOUR,
            PartySummary.RoomType.PRIVATE_3HOUR,
        ])
        self.assertNotIn(PartySummary.RoomType.TRIPLE, room_values)
        room_labels = dict(response.context["form"].fields["room_type"].choices)
        self.assertEqual(room_labels[PartySummary.RoomType.SINGLE], "Single room")
        self.assertEqual(room_labels[PartySummary.RoomType.SINGLE_VOUCHER], "Single (voucher)")

    def test_canberra_customer_menu_uses_adult_food_voucher_catalog(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.room_type = PartySummary.RoomType.SINGLE_VOUCHER
        summary.save(update_fields=("room_type",))
        response = self.client.get(reverse("customer_menu", args=(summary.customer_menu_token,)))
        self.assertContains(response, "Your package includes a")
        self.assertContains(response, "$100")
        self.assertContains(response, "food voucher")
        self.assertContains(response, "Adult food order total")
        self.assertContains(response, "Balance after voucher")
        self.assertContains(response, "Mixed fryer platter (assorted)")
        self.assertContains(response, "Dessert")
        self.assertContains(response, "Mini cupcakes")
        self.assertContains(response, "Yogurt berries smoothie")
        self.assertContains(response, 'name="kids_dessert_0_selected"', html=False)
        self.assertContains(response, 'name="voucher_menu_notes"', html=False)
        self.assertContains(response, 'name="voucher_drinks_note"', html=False)
        self.assertContains(response, "1 water jug")
        self.assertNotContains(response, 'name="triple_fryer"', html=False)

    def test_canberra_customer_food_balance_deducts_voucher(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        data = self._customer_menu_data()
        data["room_type"] = PartySummary.RoomType.SINGLE_VOUCHER
        data["voucher_menu_notes"] = "Please label the vegetarian platters."
        data["voucher_drinks_note"] = "Orange juice, please."
        response = self.client.post(
            reverse("customer_menu", args=(summary.customer_menu_token,)),
            data,
        )
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        self.assertTrue(summary.menu_items.filter(category="adult").exists())
        self.assertEqual(summary.menu_items.filter(category="extra").count(), 0)
        self.assertEqual(summary.extra_food_total, Decimal("0.00"))
        self.assertEqual(summary.food_ordered_total, Decimal("270.00"))
        self.assertEqual(summary.menu_items.get(item="Fruit Platter").amount, Decimal("78.00"))
        self.assertEqual(summary.food_voucher_amount, Decimal("100.00"))
        self.assertEqual(summary.extra_food_balance, Decimal("170.00"))
        self.assertEqual(summary.total_balance, Decimal("969.00"))
        self.assertEqual(summary.voucher_menu_notes, "Please label the vegetarian platters.")
        self.assertEqual(summary.menu_items.get(item="Soft drinks / juice").quantity, "1 jug")
        self.assertEqual(summary.menu_items.get(item="Soft drinks / juice").notes, "Orange juice, please.")
        self.assertEqual(summary.menu_items.get(item="Refillable water").quantity, "1 jug")
        self.client.force_login(self.emma)
        staff_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(staff_response, "Food ordered")
        self.assertContains(staff_response, "Price")
        self.assertContains(staff_response, 'name="adult-0-amount"', html=False)

    def test_canberra_voucher_packages_save_their_included_drink_quantities(self):
        expected_drinks = {
            PartySummary.RoomType.SINGLE_VOUCHER: "1 jug",
            PartySummary.RoomType.DOUBLE_LITE: "2 jugs",
            PartySummary.RoomType.PRIVATE_2HOUR: "6 jugs",
            PartySummary.RoomType.PRIVATE_3HOUR: "6 jugs",
        }
        for room_type, expected_quantity in expected_drinks.items():
            with self.subTest(room_type=room_type):
                summary = self._create_summary(location=self.canberra, user=self.emma)
                data = self._customer_menu_data()
                data["room_type"] = room_type
                data["voucher_drinks_note"] = "Coke Zero and orange juice"

                response = self.client.post(
                    reverse("customer_menu", args=(summary.customer_menu_token,)), data,
                )

                self.assertRedirects(
                    response,
                    reverse("customer_menu_thanks", args=(summary.customer_menu_token,)),
                )
                summary.refresh_from_db()
                drinks = summary.menu_items.get(category="adult", item="Soft drinks / juice")
                water = summary.menu_items.get(category="adult", item="Refillable water")
                self.assertEqual(drinks.quantity, expected_quantity)
                self.assertEqual(drinks.notes, "Coke Zero and orange juice")
                self.assertEqual(water.quantity, "1 jug")

    def test_all_canberra_packages_allow_two_kids_food_and_two_dessert_types(self):
        room_types = (
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.SINGLE_VOUCHER,
            PartySummary.RoomType.DOUBLE_LITE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.PRIVATE_2HOUR,
            PartySummary.RoomType.PRIVATE_3HOUR,
        )
        for room_type in room_types:
            with self.subTest(room_type=room_type):
                summary = self._create_summary(location=self.canberra, user=self.emma)
                data = self._customer_menu_data()
                data["room_type"] = room_type
                if room_type == PartySummary.RoomType.SINGLE:
                    data.update({
                        "adult_fryer": "Mixed Fryer platter",
                        "adult_starter": "Mini Burger sliders - 10pcs (Pork)",
                    })
                elif room_type == PartySummary.RoomType.DOUBLE:
                    data.update({
                        "adult_fryer": "Mixed Fryer platter",
                        "adult_starter": "Mini Burger sliders - 10pcs (Pork)",
                        "adult_main": "__four_pizzas__",
                        "adult_pasta": "Chicken Pesto Pasta Bowl",
                    })

                response = self.client.post(
                    reverse("customer_menu", args=(summary.customer_menu_token,)), data,
                )

                self.assertRedirects(
                    response,
                    reverse("customer_menu_thanks", args=(summary.customer_menu_token,)),
                )
                self.assertEqual(summary.menu_items.filter(category="kids").count(), 5)

    def test_voucher_food_uses_editable_unit_price_and_quantity(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.room_type = PartySummary.RoomType.SINGLE_VOUCHER
        summary.save(update_fields=("room_type",))
        PartyMenuItem.objects.create(
            summary=summary,
            category=PartyMenuItem.Category.ADULT,
            quantity="2",
            item="Pizza (Pepperoni)",
            amount=Decimal("17.50"),
        )
        self.assertEqual(summary.food_ordered_total, Decimal("35.00"))

        self.client.force_login(self.emma)
        response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertContains(response, 'value="17.50"', html=False)
        self.assertNotContains(response, "Other charges / adjustments")

    def test_voucher_food_custom_price_survives_save_and_reload(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.room_type = PartySummary.RoomType.SINGLE_VOUCHER
        summary.package_name = PartySummary.Package.SINGLE_WEEKDAY
        summary.package_amount = Decimal("799.00")
        summary.save(update_fields=("room_type", "package_name", "package_amount"))
        PartyMenuItem.objects.create(
            summary=summary,
            category=PartyMenuItem.Category.ADULT,
            quantity="1",
            item="Taco platter 12pcs (Black Beans)",
            amount=Decimal("68.00"),
        )
        self.client.force_login(self.flora)
        data = self._post_data()
        data.update({
            "location": str(self.canberra.id),
            "room_type": PartySummary.RoomType.SINGLE_VOUCHER,
            "package_name": PartySummary.Package.SINGLE_WEEKDAY,
            "package_amount": "799.00",
        })
        data.update(formset_data("adult", [{
            "quantity": "1",
            "item": "Taco platter 12pcs (Black Beans)",
            "amount": "82.00",
        }]))

        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data)

        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        item = summary.menu_items.get(category=PartyMenuItem.Category.ADULT)
        self.assertEqual(item.amount, Decimal("82.00"))
        reload_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertEqual(
            reload_response.context["adult_formset"].forms[0].initial["amount"],
            Decimal("82.00"),
        )

        data.update(formset_data("adult", [{
            "quantity": "1",
            "item": "Taco platter 12pcs (Black Beans)",
            "amount": "0.00",
        }]))
        response = self.client.post(reverse("party_summary_edit", args=(summary.id,)), data)
        self.assertRedirects(response, reverse("party_summary_edit", args=(summary.id,)))
        item = summary.menu_items.get(category=PartyMenuItem.Category.ADULT)
        self.assertEqual(item.amount, Decimal("0.00"))
        reload_response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertEqual(
            reload_response.context["adult_formset"].forms[0].initial["amount"],
            Decimal("0.00"),
        )

    def test_staff_form_replaces_adult_food_to_avoid_with_voucher_notes(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        summary.room_type = PartySummary.RoomType.SINGLE_VOUCHER
        summary.save(update_fields=("room_type",))
        self.client.force_login(self.emma)
        response = self.client.get(reverse("party_summary_edit", args=(summary.id,)))
        self.assertNotContains(response, "Adult food to avoid")
        self.assertContains(response, "Food voucher menu notes")
        content = response.content.decode()
        self.assertEqual(content.count('name="dietary_requirements"'), 1)
        self.assertLess(content.index('name="dietary_requirements"'), content.index("Adult menu"))

    def test_canberra_voucher_amount_depends_on_room_type(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        expected = {
            PartySummary.RoomType.SINGLE: Decimal("0.00"),
            PartySummary.RoomType.SINGLE_VOUCHER: Decimal("100.00"),
            PartySummary.RoomType.DOUBLE_LITE: Decimal("180.00"),
            PartySummary.RoomType.DOUBLE: Decimal("0.00"),
            PartySummary.RoomType.PRIVATE_2HOUR: Decimal("400.00"),
            PartySummary.RoomType.PRIVATE_3HOUR: Decimal("400.00"),
        }
        for room_type, voucher in expected.items():
            summary.room_type = room_type
            self.assertEqual(summary.food_voucher_amount, voucher)

    def test_canberra_single_room_saves_three_included_adult_foods(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        data = self._customer_menu_data()
        data.update({
            "room_type": PartySummary.RoomType.SINGLE,
            "adult_fryer": "Mixed Fryer platter",
            "adult_starter": "Mini Burger sliders - 10pcs (Pork)",
        })
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        adult_items = summary.menu_items.filter(category=PartyMenuItem.Category.ADULT)
        self.assertEqual(summary.food_voucher_amount, Decimal("0.00"))
        self.assertTrue(adult_items.filter(item="Mixed Fryer platter").exists())
        self.assertTrue(adult_items.filter(item="Seasonal fruit platter").exists())
        self.assertTrue(adult_items.filter(item="Mini Burger sliders - 10pcs (Pork)").exists())
        self.assertEqual(adult_items.get(item="Soft drinks / juice").quantity, "1 jug")
        self.assertFalse(adult_items.filter(item__startswith="Pizza").exists())

    def test_canberra_double_room_saves_included_adult_menu_and_dessert(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        data = self._customer_menu_data()
        data.update({
            "room_type": PartySummary.RoomType.DOUBLE,
            "adult_fryer": "Mixed Fryer platter",
            "adult_starter": "Mini Burger sliders - 10pcs (Pork)",
            "adult_main": "__four_pizzas__",
            "adult_pasta": "Chicken Pesto Pasta Bowl",
            "triple_pizza_0_qty": "2",
            "triple_pizza_1_qty": "1",
            "triple_pizza_2_qty": "1",
            "triple_pizza_3_qty": "0",
            "triple_fruit_note": "No kiwi",
            "triple_pizza_note": "Cut into small slices",
            "triple_drinks_note": "Coke and juice",
        })
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        pizza_rows = summary.menu_items.filter(category="adult", item__startswith="Pizza")
        self.assertEqual(pizza_rows.count(), 3)
        self.assertEqual(sum(int(row.quantity) for row in pizza_rows), 4)
        self.assertEqual(pizza_rows.first().notes, "Cut into small slices")
        self.assertTrue(summary.menu_items.filter(category="adult", item="Seasonal fruit platter").exists())
        self.assertTrue(summary.menu_items.filter(category="kids", item="Mini cupcakes").exists())
        self.assertTrue(summary.menu_items.filter(category="kids", item="Yogurt berries smoothie").exists())
        self.assertEqual(summary.menu_items.filter(category="extra").count(), 2)
        self.assertEqual(summary.extra_food_total, Decimal("270.00"))

    def test_canberra_double_pizza_flavour_quantities_must_add_up_to_four(self):
        summary = self._create_summary(location=self.canberra, user=self.emma)
        data = self._customer_menu_data()
        data.update({
            "room_type": PartySummary.RoomType.DOUBLE,
            "adult_fryer": "Mixed Fryer platter",
            "adult_starter": "Mini Burger sliders - 10pcs (Pork)",
            "adult_main": "__four_pizzas__",
            "adult_pasta": "Chicken Pesto Pasta Bowl",
            "triple_pizza_0_qty": "1",
            "triple_pizza_1_qty": "1",
            "triple_pizza_2_qty": "1",
            "triple_pizza_3_qty": "0",
        })
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "pizza flavour quantities must add up to 4")
        summary.refresh_from_db()
        self.assertIsNone(summary.customer_menu_submitted_at)

    def test_customer_menu_is_read_only_within_24_hours_of_party(self):
        summary = self._create_summary()
        summary.party_date = timezone.localdate()
        summary.party_time = "11:59pm"
        summary.save(update_fields=("party_date", "party_time"))
        public_url = reverse("customer_menu", args=(summary.customer_menu_token,))

        response = self.client.get(public_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Online menu changes are now closed")
        self.assertContains(response, "contact your Party Manager")
        self.assertContains(response, "customer-menu-lockable\" disabled", html=False)
        self.assertNotContains(response, "Submit food selection")

        data = self._customer_menu_data()
        data["owner_name"] = "Should Not Save"
        response = self.client.post(public_url, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your changes were not submitted")
        summary.refresh_from_db()
        self.assertEqual(summary.owner_name, "Rebecca Power")
        self.assertIsNone(summary.customer_menu_submitted_at)
        self.assertFalse(summary.menu_items.exists())

    def test_customer_menu_remains_editable_more_than_24_hours_before_party(self):
        summary = self._create_summary()
        party_start = timezone.localtime(timezone.now()) + timedelta(hours=25)
        summary.party_date = party_start.date()
        summary.party_time = party_start.strftime("%I:%M%p")
        summary.save(update_fields=("party_date", "party_time"))

        response = self.client.get(reverse("customer_menu", args=(summary.customer_menu_token,)))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "until 24 hours before your party")
        self.assertContains(response, "Submit food selection")
        self.assertNotContains(response, "Online menu changes are now closed")

    def test_customer_submission_updates_party_menu_and_balance(self):
        summary = self._create_summary()
        response = self.client.post(
            reverse("customer_menu", args=(summary.customer_menu_token,)),
            self._customer_menu_data(),
        )
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        self.assertEqual(summary.party_date.isoformat(), "2026-09-12")
        self.assertEqual(summary.party_time, "2:00pm-5:00pm")
        self.assertEqual(summary.food_ready, "Ready 30 minutes after the party starts")
        self.assertEqual(summary.adults_count, 18)
        self.assertEqual(summary.dietary_requirements, "One child has a nut allergy")
        self.assertEqual(summary.adult_food_avoid, "No shellfish")
        self.assertIsNotNone(summary.customer_menu_submitted_at)
        self.assertEqual(summary.menu_items.filter(category="kids", item="Nuggets & Chips").get().quantity, "7")
        self.assertFalse(summary.menu_items.filter(category="kids", item="Mini cupcakes").exists())
        self.assertEqual(summary.menu_items.filter(category="kids", item__startswith="Pizza").count(), 0)
        self.assertEqual(summary.menu_items.filter(category="adult", item__startswith="Pizza").count(), 4)
        self.assertEqual(summary.menu_items.filter(category="extra").count(), 2)
        self.assertEqual(summary.extra_food_total, Decimal("270.00"))
        fruit = summary.menu_items.get(category="extra", item="Fruit Platter")
        self.assertEqual(fruit.quantity, "2")
        self.assertEqual(fruit.amount, Decimal("156.00"))

    def test_customer_submission_accepts_null_origin_from_embedded_browser(self):
        summary = self._create_summary()
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(
            reverse("customer_menu", args=(summary.customer_menu_token,)),
            self._customer_menu_data(),
            HTTP_ORIGIN="null",
        )
        self.assertRedirects(
            response,
            reverse("customer_menu_thanks", args=(summary.customer_menu_token,)),
        )
        summary.refresh_from_db()
        self.assertIsNotNone(summary.customer_menu_submitted_at)

    def test_essential_package_saves_two_pizzas_and_one_drink(self):
        summary = self._create_summary()
        data = self._customer_menu_data()
        data.update({
            "room_type": PartySummary.RoomType.SINGLE,
            "triple_pizza_0_qty": "1",
            "triple_pizza_1_qty": "1",
            "triple_pizza_2_qty": "0",
            "triple_pizza_3_qty": "0",
        })
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        adult_items = summary.menu_items.filter(category="adult")
        self.assertEqual(sum(int(row.quantity) for row in adult_items.filter(item__startswith="Pizza")), 2)
        self.assertEqual(adult_items.get(item="Soft drinks / juice").quantity, "1 jug")
        self.assertFalse(adult_items.filter(item__icontains="salad").exists())

    def test_private_package_saves_sandwiches_and_eight_drinks(self):
        summary = self._create_summary()
        data = self._triple_customer_menu_data()
        data.update({
            "room_type": PartySummary.RoomType.PRIVATE,
            "private_sandwich": "Finger sandwiches 16pcs (Tuna)",
            "private_sandwich_note": "No mayonnaise",
        })
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        adult_items = summary.menu_items.filter(category="adult")
        sandwich = adult_items.get(item="Finger sandwiches 16pcs (Tuna)")
        self.assertEqual(sandwich.notes, "No mayonnaise")
        self.assertEqual(adult_items.get(item="Soft drinks / juice").quantity, "8 jugs")

    def test_customer_kids_quantities_must_match_children(self):
        summary = self._create_summary()
        data = self._customer_menu_data()
        data["kids_hot_3_qty"] = "4"
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "hot food quantities must add up")
        summary.refresh_from_db()
        self.assertIsNone(summary.customer_menu_submitted_at)
        self.assertFalse(summary.menu_items.exists())

    def test_customer_cannot_choose_more_than_two_kids_options(self):
        summary = self._create_summary()
        data = self._customer_menu_data()
        data["kids_hot_1_selected"] = "on"
        data["kids_hot_1_qty"] = "1"
        data["kids_hot_3_qty"] = "4"
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose no more than two hot food options")

    def test_southland_triple_menu_is_selected_by_room_type_and_saves_notes(self):
        summary = self._create_summary()
        response = self.client.post(
            reverse("customer_menu", args=(summary.customer_menu_token,)),
            self._triple_customer_menu_data(),
        )
        self.assertRedirects(response, reverse("customer_menu_thanks", args=(summary.customer_menu_token,)))
        summary.refresh_from_db()
        self.assertEqual(summary.room_type, PartySummary.RoomType.TRIPLE)
        self.assertEqual(summary.owner_name, "Triple Customer")
        self.assertEqual(summary.food_ready, "Ready at 3:15 PM")
        self.assertEqual(summary.kids_count, 25)
        pizza_rows = summary.menu_items.filter(category="adult", item__startswith="Pizza")
        self.assertEqual(pizza_rows.count(), 3)
        self.assertEqual(sum(int(row.quantity) for row in pizza_rows), 4)
        self.assertEqual(
            summary.menu_items.get(category="adult", item="Vege Fryer Platter").notes,
            "No onion",
        )
        self.assertEqual(
            summary.menu_items.get(category="adult", item="Seasonal fruit platter").notes,
            "No kiwi",
        )
        self.assertEqual(
            summary.menu_items.get(category="adult", item="Pesto pasta bowl without chicken").notes,
            "No parmesan",
        )
        self.assertEqual(summary.menu_items.get(category="adult", item="Soft drinks / juice").quantity, "6 jugs")

    def test_triple_pizza_flavour_quantities_must_add_up_to_four(self):
        summary = self._create_summary()
        data = self._triple_customer_menu_data()
        data["triple_pizza_2_qty"] = "0"
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "pizza flavour quantities must add up to 4")
        summary.refresh_from_db()
        self.assertIsNone(summary.customer_menu_submitted_at)

    def test_triple_menu_requires_one_main_package_choice(self):
        summary = self._create_summary()
        data = self._triple_customer_menu_data()
        data["triple_taco"] = ""
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose one option")
        summary.refresh_from_db()
        self.assertIsNone(summary.customer_menu_submitted_at)

    def test_earlier_food_ready_requires_a_time(self):
        summary = self._create_summary()
        data = self._triple_customer_menu_data()
        data["food_ready_time"] = ""
        response = self.client.post(reverse("customer_menu", args=(summary.customer_menu_token,)), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter the earlier time")
