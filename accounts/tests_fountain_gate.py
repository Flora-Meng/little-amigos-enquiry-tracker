from django.test import TestCase
from django.urls import reverse

from party_summaries.forms import CustomerMenuForm, room_choices_for_location
from party_summaries.models import PartySummary

from .models import Location, SouthlandShowcaseInvite, User


class FountainGateConfigurationTests(TestCase):
    def setUp(self):
        self.location = Location.objects.get(code=Location.Code.FOUNTAIN_GATE)
        self.user = User.objects.get(email="fountaingate@littleamigos.com")

    def test_location_account_is_seeded_and_scoped(self):
        self.assertEqual(self.user.location, self.location)
        self.assertEqual(self.user.role, User.Role.STAFF)
        self.assertTrue(self.user.password_reset_required)

    def test_party_guide_matches_southland_without_triple_package(self):
        response = self.client.get(reverse("fountaingate_party_guide"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Little Amigos Fountain Gate")
        self.assertContains(response, "Essential")
        self.assertContains(response, "Signature")
        self.assertContains(response, "Private")
        self.assertNotContains(response, "Triple room")
        self.assertNotContains(response, "Ultimate package")
        self.assertContains(response, "$2,199")
        self.assertContains(response, "$2,399")
        self.assertContains(response, "30 kids included")
        self.assertContains(response, "4 jugs of soft drinks/juice")
        self.assertNotContains(response, "$2,699")

    def test_question_is_saved_against_fountain_gate(self):
        response = self.client.post(
            reverse("fountaingate_party_guide"),
            {
                "customer_name": "Taylor",
                "customer_email": "taylor@example.com",
                "selected_package": "signature",
                "selected_theme": "",
                "selected_addons": "[]",
                "customer_question": "Is Saturday available?",
            },
        )
        self.assertEqual(response.status_code, 302)
        invite = SouthlandShowcaseInvite.objects.get(customer_name="Taylor")
        self.assertEqual(invite.location, self.location)

    def test_room_and_package_choices_exclude_triple(self):
        room_values = {str(value) for value, _label in room_choices_for_location(self.location.code)}
        package_values = {
            str(value)
            for value, _label in PartySummary.package_choices_for_location(self.location.code)
        }
        self.assertNotIn(str(PartySummary.RoomType.TRIPLE), room_values)
        self.assertNotIn(str(PartySummary.Package.TRIPLE_WEEKDAY), package_values)
        self.assertNotIn(str(PartySummary.Package.TRIPLE_WEEKEND), package_values)
        self.assertEqual(
            PartySummary.package_prices_for_location(self.location.code)[
                PartySummary.Package.PRIVATE_WEEKDAY
            ],
            2199,
        )

    def test_private_menu_uses_only_fountain_gate_pdf_inclusions(self):
        form = CustomerMenuForm(
            {
                "party_date": "2027-01-30",
                "party_time": "5pm-8pm",
                "owner_name": "Taylor",
                "owner_number": "0400000000",
                "room_type": PartySummary.RoomType.PRIVATE,
                "kids_count": 1,
                "adults_count": 1,
                "food_ready_choice": "after_30",
                "kids_hot_0_selected": "on",
                "kids_hot_0_qty": 1,
                "triple_fryer": "Mixed Fryer platter",
                "triple_pizza_0_qty": 4,
                "triple_salad": "Greek salad bowl",
                "triple_burger": "Mini burger platter 10pcs (Chicken)",
                "triple_taco": "Taco platter 12pcs (Karaage chicken)",
                "triple_pasta": "Chicken pesto pasta bowl",
            },
            venue_code=Location.Code.FOUNTAIN_GATE,
        )
        self.assertTrue(form.is_valid(), form.errors.as_json())
        self.assertEqual(
            [label for _value, label in form.package_pizza_choices],
            ["Margherita", "BBQ Chicken", "Pepperoni", "Meat lovers"],
        )
        burger_values = {value for value, _label in form.fields["triple_burger"].choices}
        self.assertIn("Mini burger platter 10pcs (Chicken)", burger_values)
        self.assertIn("Mini burger platter 10pcs (Beef)", burger_values)

