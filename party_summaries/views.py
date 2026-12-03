from datetime import datetime, timedelta
from decimal import Decimal
from io import BytesIO
import re
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST
from django.views.decorators.csrf import csrf_exempt

from accounts.models import Location, User

from .forms import (
    ADULT_FRYER_CHOICES,
    ADULT_MAIN_CHOICES,
    ADULT_PASTA_CHOICES,
    ADULT_STARTER_CHOICES,
    EXTRA_MENU_OPTIONS,
    KIDS_DESSERT_CHOICES,
    KIDS_HOT_FOOD_CHOICES,
    PRIVATE_SANDWICH_CHOICES,
    TRIPLE_BURGER_CHOICES,
    TRIPLE_FRYER_CHOICES,
    TRIPLE_PASTA_CHOICES,
    TRIPLE_PIZZA_CHOICES,
    TRIPLE_SALAD_CHOICES,
    TRIPLE_SUSHI_CHOICES,
    TRIPLE_TACO_CHOICES,
    TRIPLE_TOAST_CHOICES,
    CustomerMenuForm,
    CustomerPartyIntakeForm,
    PartyIntakeLinkForm,
    PartySummaryForm,
    menu_formsets,
    package_burger_choices_for_location,
    package_pizza_choices_for_location,
    room_choices_for_location,
)
from .models import (
    PartyBillItem, PartyIntakeLink, PartyMenuItem, PartySummary,
    VOUCHER_FOOD_PRICE_LOOKUP, menu_quantity_number, voucher_food_unit_price,
)
from .pdf import (
    build_invoice_summary_pdf, build_invoice_summaries_pdf,
    build_party_summaries_pdf, build_party_summary_pdf,
    build_selected_invoice_summaries_pdf,
)


ADULT_MENU_OPTIONS = [
    "Drink", "Water", "Mix Fryer platter", "Mix Fryer platter (Vege)", "Fruit Platter",
    "Mini burger 10pcs (Pork)", "Mini burger 10pcs (Prawn)", "Mini burger 10pcs (Vege)",
    "Finger Sandwiches 16pcs (Tuna)", "Finger Sandwiches 16pcs (Egg)",
    "Finger Sandwiches 16pcs (Cheese & Tomato)", "Japanese sushi platter (assorted)",
    "Japanese sushi platter (vege)", "Taco platter 12pcs (Karaage chicken)",
    "Taco platter 12pcs (Fish)", "Taco platter 12pcs (Black Beans)", "Pizza (Margherita)",
    "Pizza (Pepperoni)", "Pizza (Vege)", "Pizza (Cheese)", "Smoked Salmon Avocado Toast 10pcs",
    "Millennial Mushroom Toast 10pcs", "Ham and Cheese Toast 10pcs", "Cheese Toast 10pcs",
    "Chicken Pesto Pasta Bowl", "Pesto Pasta Bowl without chicken", "Greek Salad Bowl",
    "Rice paper roll - 12 pcs (Tofu)", "Rice paper roll - 12 pcs (Prawn)", "Caesar chicken salad",
    "Mixed Grilled platter", "Grilled salmon platter 10pcs", "Lamb Souvlaki platter",
    "Grilled chicken breast platter", "Grilled Beef Skewer platter 10pcs", "Grilled Pork ribs platter",
    "Grilled Lobster platter", "Beef Ragu Spaghetti", "Creamy Prawn Linguine",
    "Greek Salad Bowl with Grilled chicken", "Cocktail Prawn Salad", "Chips Tray", "Spring rolls tray",
    "Karaage Chicken Tray 15pcs", "Wedges & Chips Tray", "Calamari & Chips Tray", "Nuggets Tray",
    "Chicken Schnitzel Wrap platter 10 halves", "Spaghetti Bolognese", "Sweet potato chips tray",
    "Mini Burger Sliders (Beef)", "Mini Burger Sliders (Chicken)", "Air Fryer Platter",
    "Wrap Box 10 halves", "Rice Paper Roll", "Pizza (BBQ Chicken)", "Tomato Bruschetta (10 pcs)",
    "Skewer Box", "Dip Platter", "Caesar salad", "Greek salad", "sushi platter",
    "fruit platter (medium)", "3-tier dessert",
]
KIDS_MENU_OPTIONS = [
    "Nuggets & Chips", "Fish fingers & Chips", "Ham & Cheese Toast", "Spring rolls & Chips",
    "Kid spaghetti", "Tomato & Cheese Toast", "Mini cupcakes", "Yogurt berries smoothie",
]


def summaries_visible_to(user):
    queryset = PartySummary.objects.select_related("location", "created_by").annotate(
        extra_food_total_value=Coalesce(
            Sum("menu_items__amount", filter=Q(menu_items__category=PartyMenuItem.Category.EXTRA)),
            Value(Decimal("0.00")), output_field=DecimalField(max_digits=10, decimal_places=2),
        )
    )
    if user.role == User.Role.ADMIN:
        return queryset
    if user.role == User.Role.STAFF and user.location_id:
        return queryset.filter(location_id=user.location_id)
    return queryset.none()


def _visible_or_404(user, summary_id):
    return get_object_or_404(summaries_visible_to(user), id=summary_id)


def intake_links_visible_to(user):
    queryset = PartyIntakeLink.objects.select_related(
        "location", "summary", "created_by", "e_invitation_completed_by",
    )
    if user.role == User.Role.ADMIN:
        return queryset
    if user.role == User.Role.STAFF and user.location_id:
        return queryset.filter(location_id=user.location_id)
    return queryset.none()


def _menu_initial(summary=None):
    if summary is None:
        return {"adult": [{"quantity": "2 Jar", "item": "Drink"}, {"quantity": "1 Jar", "item": "Water"}], "kids": [], "extra": [], "bill": []}
    result = {"adult": [], "kids": [], "extra": [], "bill": []}
    for item in summary.menu_items.all():
        row = {"quantity": item.quantity, "item": item.item, "notes": item.notes, "amount": item.amount}
        if item.category == PartyMenuItem.Category.EXTRA:
            quantity = menu_quantity_number(item.quantity)
            known_unit_price = voucher_food_unit_price(item.item)
            if known_unit_price and item.amount in (known_unit_price, known_unit_price * quantity):
                row["amount"] = known_unit_price
            elif quantity:
                row["amount"] = item.amount / quantity
        elif summary.uses_food_voucher and item.category == PartyMenuItem.Category.ADULT:
            unit_price = voucher_food_unit_price(item.item)
            quantity = menu_quantity_number(item.quantity)
            if unit_price and quantity > 1 and item.amount == unit_price * quantity:
                row["amount"] = unit_price
        result[item.category].append(row)
    result["bill"] = [{"name": item.name, "amount": item.amount} for item in summary.bill_items.all()]
    return result


def _save_menu_items(summary, formsets):
    summary.menu_items.all().delete()
    categories = (("adult_formset", PartyMenuItem.Category.ADULT), ("kids_formset", PartyMenuItem.Category.KIDS), ("extra_formset", PartyMenuItem.Category.EXTRA))
    rows = []
    for key, category in categories:
        for position, form in enumerate(formsets[key].ordered_forms):
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            item = (form.cleaned_data.get("item") or "").strip()
            if not item:
                continue
            quantity = (form.cleaned_data.get("quantity") or "").strip()
            amount = form.cleaned_data.get("amount") or Decimal("0.00")
            if category == PartyMenuItem.Category.EXTRA:
                amount *= menu_quantity_number(quantity)
            rows.append(PartyMenuItem(summary=summary, category=category,
                quantity=quantity, item=item,
                notes=(form.cleaned_data.get("notes") or "").strip(),
                amount=amount, position=position))
    PartyMenuItem.objects.bulk_create(rows)
    summary.bill_items.all().delete()
    bill_rows = []
    for position, form in enumerate(formsets["bill_formset"]):
        if not form.cleaned_data or form.cleaned_data.get("DELETE"):
            continue
        name = (form.cleaned_data.get("name") or "").strip()
        if not name:
            continue
        bill_rows.append(PartyBillItem(
            summary=summary, name=name,
            amount=form.cleaned_data.get("amount") or Decimal("0.00"), position=position,
        ))
    PartyBillItem.objects.bulk_create(bill_rows)


def _save_decoration_example(summary, form):
    if form.cleaned_data.get("remove_decoration_example"):
        summary.decoration_example = None
        summary.decoration_example_name = ""
        summary.decoration_example_content_type = ""
    upload = form.cleaned_data.get("decoration_example_upload")
    if upload:
        summary.decoration_example = upload.read()
        summary.decoration_example_name = upload.name[:255]
        summary.decoration_example_content_type = upload.content_type
    summary.save(update_fields=(
        "decoration_example", "decoration_example_name", "decoration_example_content_type", "updated_at",
    ))


def _save_decoration_reference(summary, form):
    if form.cleaned_data.get("remove_decoration_reference"):
        summary.decoration_reference = None
        summary.decoration_reference_name = ""
        summary.decoration_reference_content_type = ""
    upload = form.cleaned_data.get("decoration_reference_upload")
    if upload:
        summary.decoration_reference = upload.read()
        summary.decoration_reference_name = upload.name[:255]
        summary.decoration_reference_content_type = upload.content_type
    summary.save(update_fields=(
        "decoration_reference", "decoration_reference_name",
        "decoration_reference_content_type", "updated_at",
    ))


def _save_invoice_file(summary, form):
    if form.cleaned_data.get("remove_invoice_file"):
        summary.invoice_file = None
        summary.invoice_file_name = ""
        summary.invoice_file_content_type = ""
    upload = form.cleaned_data.get("invoice_file_upload")
    if upload:
        summary.invoice_file = upload.read()
        summary.invoice_file_name = upload.name[:255]
        summary.invoice_file_content_type = upload.content_type
    summary.save(update_fields=(
        "invoice_file", "invoice_file_name", "invoice_file_content_type", "updated_at",
    ))


@login_required
def party_summary_list(request):
    summaries = summaries_visible_to(request.user).defer(
        "invoice_file", "decoration_example", "decoration_reference",
    )
    search = request.GET.get("search", "").strip()
    party_date = request.GET.get("party_date", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    selected_location = request.GET.get("location", "").strip()
    if search:
        summaries = summaries.filter(Q(owner_name__icontains=search) | Q(owner_number__icontains=search)
            | Q(kids_name__icontains=search) | Q(theme__icontains=search) | Q(location__name__icontains=search))
    if party_date:
        summaries = summaries.filter(party_date=party_date)
    available_locations = Location.objects.order_by("name")
    if request.user.role == User.Role.STAFF:
        available_locations = available_locations.filter(id=request.user.location_id)
    available_locations = list(available_locations)
    allowed_location_codes = {location.code for location in available_locations}
    if selected_location in allowed_location_codes:
        summaries = summaries.filter(location__code=selected_location)
    else:
        selected_location = ""
    if date_from:
        try:
            date_from_value = datetime.strptime(date_from, "%Y-%m-%d").date()
        except ValueError:
            date_from = ""
        else:
            summaries = summaries.filter(party_date__gte=date_from_value)
    if date_to:
        try:
            date_to_value = datetime.strptime(date_to, "%Y-%m-%d").date()
        except ValueError:
            date_to = ""
        else:
            summaries = summaries.filter(party_date__lte=date_to_value)
    summaries = list(summaries.order_by("-party_date", "-updated_at"))
    weeks = []
    for summary in summaries:
        week_start = summary.party_date - timedelta(days=summary.party_date.weekday())
        if not weeks or weeks[-1]["start"] != week_start:
            weeks.append({"start": week_start, "end": week_start + timedelta(days=6), "locations": []})
        locations = weeks[-1]["locations"]
        location_group = next((group for group in locations if group["location"].id == summary.location_id), None)
        if location_group is None:
            location_group = {"location": summary.location, "summaries": []}
            locations.append(location_group)
        location_group["summaries"].append(summary)
    location_order = {
        Location.Code.SOUTHLAND: 0,
        Location.Code.FOUNTAIN_GATE: 1,
        Location.Code.CANBERRA: 2,
    }
    current_week_start = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
    for week in weeks:
        week["locations"].sort(key=lambda group: location_order.get(group["location"].code, 99))
        week["is_current_week"] = week["start"] == current_week_start
    # Keep every other week in the existing newest-first order and only pin this week.
    weeks.sort(key=lambda week: not week["is_current_week"])
    e_invitation_tasks = list(
        intake_links_visible_to(request.user)
        .filter(submitted_at__isnull=False, e_invitation_completed_at__isnull=True)
        .order_by("submitted_at")
    )
    return render(request, "party_summaries/list.html", {"summaries": summaries, "week_groups": weeks,
        "result_count": len(summaries), "search": search, "party_date": party_date,
        "date_from": date_from, "date_to": date_to, "selected_location": selected_location,
        "available_locations": available_locations, "e_invitation_tasks": e_invitation_tasks})


@login_required
@require_POST
def party_summary_bulk_action(request):
    selected_ids = list(dict.fromkeys(request.POST.getlist("summary_ids")))
    if not selected_ids:
        messages.warning(request, "Select at least one party first.")
        return redirect("party_summary_list")
    action = request.POST.get("action")
    summaries_query = (
        summaries_visible_to(request.user)
        .filter(id__in=selected_ids)
        .defer("invoice_file")
        .prefetch_related("menu_items", "bill_items")
        .order_by("party_date", "party_time", "owner_name")
    )
    if action == "upload_lark":
        summaries_query = summaries_query.defer("decoration_example", "decoration_reference")
    summaries = list(summaries_query)
    if not summaries:
        raise Http404

    if action == "download_invoice":
        if len({summary.location_id for summary in summaries}) != 1:
            messages.error(
                request,
                "Invoice summaries must be downloaded one venue at a time. Select Southland or Canberra first."
            )
            return redirect("party_summary_list")
        pdf_buffer = build_selected_invoice_summaries_pdf(summaries)
        first_date = min(summary.party_date for summary in summaries)
        last_date = max(summary.party_date for summary in summaries)
        filename = f"selected-invoice-summaries-{first_date:%Y-%m-%d}-to-{last_date:%Y-%m-%d}.pdf"
        return FileResponse(
            pdf_buffer, content_type="application/pdf", as_attachment=True, filename=filename,
        )
    if action == "upload_lark":
        from .lark import LarkAPIError, LarkConfigurationError, sync_summaries_to_lark

        try:
            result = sync_summaries_to_lark(summaries)
        except (LarkAPIError, LarkConfigurationError) as error:
            messages.error(request, str(error))
        else:
            if result["uploaded"]:
                messages.success(
                    request,
                    f"Uploaded {result['uploaded']} part{'' if result['uploaded'] == 1 else 'ies'} to Lark."
                )
            if result["skipped"]:
                messages.info(request, f"Skipped {result['skipped']} already uploaded parties.")
            if result["failed"]:
                detail = " | ".join(result["errors"][:3])
                messages.error(request, f"{result['failed']} parties failed to upload. {detail}")
        return redirect("party_summary_list")
    raise Http404


@login_required
@transaction.atomic
def party_intake_links(request):
    if request.method == "POST":
        form = PartyIntakeLinkForm(request.POST, user=request.user)
        if form.is_valid():
            intake = form.save(commit=False)
            if request.user.role == User.Role.STAFF:
                if not request.user.location_id:
                    raise Http404
                intake.location = request.user.location
            intake.created_by = request.user
            intake.save()
            messages.success(request, f"Private e-invitation form created for {intake.owner_name}.")
            return redirect("party_intake_links")
    else:
        form = PartyIntakeLinkForm(user=request.user)
    links = list(intake_links_visible_to(request.user))
    for intake in links:
        intake.customer_url = request.build_absolute_uri(
            reverse("customer_party_intake", args=(intake.token,))
        )
    room_catalog = {
        str(location.id): [
            {"value": str(value), "label": label}
            for value, label in room_choices_for_location(location.code)
        ]
        for location in Location.objects.order_by("name")
    }
    return render(request, "party_summaries/intake_links.html", {
        "form": form, "intake_links": links, "room_catalog": room_catalog,
    })


@login_required
@require_POST
@transaction.atomic
def party_intake_from_enquiry(request, enquiry_id):
    from accounts.authorization import enquiries_visible_to
    from enquiries.models import Enquiry

    enquiry = get_object_or_404(
        enquiries_visible_to(
            request.user,
            Enquiry.objects.select_related("location"),
        ),
        id=enquiry_id,
    )
    intake, created = PartyIntakeLink.objects.get_or_create(
        enquiry=enquiry,
        defaults={
            "location": enquiry.location,
            "owner_name": enquiry.name,
            "owner_number": enquiry.phone,
            "owner_email": enquiry.email,
            "created_by": request.user,
        },
    )
    if not created and intake.summary_id is None:
        intake.location = enquiry.location
        intake.owner_name = enquiry.name
        intake.owner_number = enquiry.phone
        intake.owner_email = enquiry.email
        intake.save(update_fields=(
            "location", "owner_name", "owner_number", "owner_email", "updated_at",
        ))
    messages.success(
        request,
        f"E-invitation form link {'created' if created else 'is ready'} for {enquiry.name}.",
    )
    return redirect("enquiry_detail", enquiry_id=enquiry.id)


@login_required
@require_POST
@transaction.atomic
def party_intake_complete_e_invitation(request, intake_id):
    # Keep the locking query free of nullable joins. PostgreSQL does not allow
    # FOR UPDATE on the nullable side of an outer join.
    queryset = PartyIntakeLink.objects.select_related("location")
    if request.user.role == User.Role.STAFF and request.user.location_id:
        queryset = queryset.filter(location_id=request.user.location_id)
    elif request.user.role != User.Role.ADMIN:
        queryset = queryset.none()
    intake = get_object_or_404(
        queryset.select_for_update(),
        id=intake_id,
        submitted_at__isnull=False,
    )
    intake.e_invitation_completed_at = timezone.now()
    intake.e_invitation_completed_by = request.user
    intake.save(update_fields=(
        "e_invitation_completed_at", "e_invitation_completed_by", "updated_at",
    ))
    messages.success(request, f"E-invitation marked complete for {intake.owner_name}.")
    if request.POST.get("next") == "party_summaries":
        return redirect("party_summary_list")
    return redirect("party_intake_links")


def _party_intake_initial(intake):
    if not intake.summary_id:
        initial = {}
        if intake.enquiry_id and intake.enquiry.party_date:
            initial["party_date"] = intake.enquiry.party_date
        if intake.room_type:
            initial["room_type"] = intake.get_room_type_display()
        return initial
    summary = intake.summary
    return {
        "party_date": summary.party_date,
        "party_time": summary.party_time,
        "room_type": summary.get_room_type_display() if summary.room_type else "",
        "theme": summary.theme,
        "kids_name": summary.kids_name,
        "gender": summary.gender,
        "age": summary.age,
        "rsvp_information": summary.rsvp_information,
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
@transaction.atomic
def customer_party_intake(request, token):
    # PostgreSQL rejects FOR UPDATE on the nullable side of an outer join.
    # Only join required, non-null relations while locking the intake row;
    # both ``summary`` and ``enquiry`` are nullable relations.
    queryset = PartyIntakeLink.objects.select_related("location", "created_by")
    if request.method == "POST":
        queryset = queryset.select_for_update()
    else:
        queryset = queryset.select_related("summary", "enquiry")
    intake = get_object_or_404(queryset, token=token)
    if request.method == "POST":
        form = CustomerPartyIntakeForm(request.POST)
        if form.is_valid():
            cleaned = form.cleaned_data
            summary = None
            if intake.summary_id:
                summary = PartySummary.objects.select_for_update().get(id=intake.summary_id)
            if summary is None:
                summary = PartySummary(
                    location=intake.location,
                    owner_name=intake.owner_name,
                    owner_number=intake.owner_number,
                    room_type=intake.room_type or PartySummary.RoomType.SINGLE,
                    kids_count=0,
                    adults_count=0,
                    package_name=PartySummary.Package.CUSTOM,
                    package_amount=Decimal("0.00"),
                    created_by=intake.created_by,
                )
            summary.party_date = cleaned["party_date"]
            summary.party_time = cleaned["party_time"]
            if cleaned["room_type"]:
                summary.room_type = cleaned["room_type"]
            summary.theme = cleaned["theme"]
            summary.kids_name = cleaned["kids_name"]
            summary.gender = cleaned["gender"]
            summary.age = cleaned["age"]
            summary.rsvp_information = cleaned["rsvp_information"]
            summary.save()
            intake.summary = summary
            intake.submitted_at = timezone.now()
            # A new or updated customer submission always needs the invitation
            # to be checked and prepared again.
            intake.e_invitation_completed_at = None
            intake.e_invitation_completed_by = None
            intake.save(update_fields=(
                "summary", "submitted_at", "e_invitation_completed_at",
                "e_invitation_completed_by", "updated_at",
            ))
            return redirect("customer_party_intake_thanks", token=intake.token)
    else:
        form = CustomerPartyIntakeForm(initial=_party_intake_initial(intake))
    return _no_store(render(request, "party_summaries/customer_party_intake.html", {
        "intake": intake, "form": form,
    }))


@require_http_methods(["GET"])
def customer_party_intake_thanks(request, token):
    intake = get_object_or_404(
        PartyIntakeLink.objects.select_related("location", "summary"), token=token,
    )
    if not intake.summary_id:
        return redirect("customer_party_intake", token=token)
    return _no_store(render(request, "party_summaries/customer_party_intake_thanks.html", {
        "intake": intake,
    }))


def _form_context(form, formsets, summary=None, request=None, create_token=None):
    package_catalog = {}
    for location_code in (
        Location.Code.SOUTHLAND,
        Location.Code.FOUNTAIN_GATE,
        Location.Code.CANBERRA,
    ):
        prices = PartySummary.package_prices_for_location(location_code)
        package_catalog[str(location_code)] = [
            {"value": str(value), "label": label, "price": str(prices[value])}
            for value, label in PartySummary.package_choices_for_location(location_code)
        ]
    room_catalog = {
        str(Location.Code.SOUTHLAND): [
            {"value": str(PartySummary.RoomType.SINGLE), "label": "Single"},
            {"value": str(PartySummary.RoomType.DOUBLE), "label": "Double"},
            {"value": str(PartySummary.RoomType.TRIPLE), "label": "Triple"},
            {"value": str(PartySummary.RoomType.PRIVATE), "label": "Private"},
            {"value": str(PartySummary.RoomType.SMALL_GATHERING), "label": "Small gathering"},
        ],
        str(Location.Code.CANBERRA): [
            {"value": str(PartySummary.RoomType.SINGLE), "label": "Single room"},
            {"value": str(PartySummary.RoomType.SINGLE_VOUCHER), "label": "Single (voucher)"},
            {"value": str(PartySummary.RoomType.DOUBLE_LITE), "label": "Double room Lite"},
            {"value": str(PartySummary.RoomType.DOUBLE), "label": "Double room"},
            {"value": str(PartySummary.RoomType.PRIVATE_2HOUR), "label": "Private 2 hour"},
            {"value": str(PartySummary.RoomType.PRIVATE_3HOUR), "label": "Private 3 hour"},
        ],
        str(Location.Code.FOUNTAIN_GATE): [
            {"value": str(PartySummary.RoomType.SINGLE), "label": "Single"},
            {"value": str(PartySummary.RoomType.DOUBLE), "label": "Double"},
            {"value": str(PartySummary.RoomType.PRIVATE), "label": "Private"},
            {"value": str(PartySummary.RoomType.SMALL_GATHERING), "label": "Small gathering"},
        ],
    }
    context = {"form": form, "summary": summary, **formsets, "adult_menu_options": ADULT_MENU_OPTIONS,
        "kids_menu_options": KIDS_MENU_OPTIONS,
        "package_catalog": package_catalog,
        "room_catalog": room_catalog,
        "location_codes": {str(location.id): location.code for location in Location.objects.all()},
        "voucher_food_prices": {name: str(price) for name, price in VOUCHER_FOOD_PRICE_LOOKUP.items()},
        "default_package_location": getattr(form, "package_location_code", Location.Code.SOUTHLAND),
        "can_toggle_confirmation": bool(request and request.user.role == User.Role.ADMIN),
        "invoice_is_image": bool(
            summary and summary.invoice_file
            and summary.invoice_file_content_type.startswith("image/")
        ),
    }
    if summary is not None and request is not None:
        context["customer_menu_url"] = request.build_absolute_uri(
            reverse("customer_menu", args=(summary.customer_menu_token,))
        )
    if summary is None:
        context["create_token"] = create_token or uuid.uuid4()
    return context


def _summary_save_redirect(summary, action=None):
    if action == "download":
        return redirect("party_summary_pdf", summary_id=summary.id)
    if action == "download_invoice":
        return redirect("party_summary_invoice_pdf", summary_id=summary.id)
    return redirect("party_summary_edit", summary_id=summary.id)


@login_required
@transaction.atomic
def party_summary_create(request):
    if request.method == "POST":
        try:
            creation_token = uuid.UUID(request.POST.get("create_token", ""))
        except (ValueError, TypeError, AttributeError):
            creation_token = uuid.uuid4()
        existing = summaries_visible_to(request.user).filter(creation_token=creation_token).first()
        if existing is not None:
            messages.info(request, "This party summary was already saved. The existing summary is open below.")
            return _summary_save_redirect(existing, request.POST.get("action"))
        form = PartySummaryForm(request.POST, request.FILES, user=request.user)
        formsets = menu_formsets(data=request.POST)
        if form.is_valid() and all(formset.is_valid() for formset in formsets.values()):
            summary = form.save(commit=False)
            if request.user.role == User.Role.STAFF:
                if not request.user.location_id:
                    raise Http404
                summary.location = request.user.location
            summary.created_by = request.user
            summary.creation_token = creation_token
            try:
                with transaction.atomic():
                    summary.save()
            except IntegrityError:
                existing = summaries_visible_to(request.user).filter(
                    creation_token=creation_token,
                ).first()
                if existing is None:
                    raise
                messages.info(
                    request,
                    "This party summary was already saved. The existing summary is open below.",
                )
                return _summary_save_redirect(existing, request.POST.get("action"))
            _save_menu_items(summary, formsets)
            _save_decoration_reference(summary, form)
            _save_decoration_example(summary, form)
            _save_invoice_file(summary, form)
            messages.success(request, f"Party summary for {summary.owner_name} was saved.")
            return _summary_save_redirect(summary, request.POST.get("action"))
    else:
        creation_token = uuid.uuid4()
        form = PartySummaryForm(user=request.user)
        formsets = menu_formsets(initial=_menu_initial())
    return render(request, "party_summaries/form.html", _form_context(
        form, formsets, request=request, create_token=creation_token,
    ))


@login_required
@transaction.atomic
def party_summary_edit(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    if request.method == "POST":
        form = PartySummaryForm(request.POST, request.FILES, instance=summary, user=request.user)
        formsets = menu_formsets(data=request.POST, editing=True)
        if form.is_valid() and all(formset.is_valid() for formset in formsets.values()):
            updated = form.save(commit=False)
            if request.user.role == User.Role.STAFF:
                updated.location = request.user.location
            updated.save()
            _save_menu_items(updated, formsets)
            _save_decoration_reference(updated, form)
            _save_decoration_example(updated, form)
            _save_invoice_file(updated, form)
            messages.success(request, "Party summary saved successfully.")
            return _summary_save_redirect(updated, request.POST.get("action"))
    else:
        form = PartySummaryForm(instance=summary, user=request.user)
        formsets = menu_formsets(initial=_menu_initial(summary), editing=True)
    return render(request, "party_summaries/form.html", _form_context(form, formsets, summary, request))


def _choice_values(choices):
    return {value for value, _label in choices}


def _customer_menu_initial(summary):
    if summary.location.code == Location.Code.CANBERRA:
        valid_room_types = {
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.SINGLE_VOUCHER,
            PartySummary.RoomType.DOUBLE_LITE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.PRIVATE_2HOUR,
            PartySummary.RoomType.PRIVATE_3HOUR,
        }
        default_room_type = PartySummary.RoomType.SINGLE
    elif summary.location.code == Location.Code.FOUNTAIN_GATE:
        valid_room_types = {
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.PRIVATE,
        }
        default_room_type = PartySummary.RoomType.DOUBLE
    else:
        valid_room_types = {
            PartySummary.RoomType.SINGLE,
            PartySummary.RoomType.DOUBLE,
            PartySummary.RoomType.TRIPLE,
            PartySummary.RoomType.PRIVATE,
        }
        default_room_type = PartySummary.RoomType.DOUBLE
    initial = {
        "party_date": summary.party_date,
        "party_time": summary.party_time,
        "owner_name": summary.owner_name,
        "owner_number": summary.owner_number,
        "room_type": summary.room_type if summary.room_type in valid_room_types else default_room_type,
        "kids_count": summary.kids_count or 1,
        "adults_count": summary.adults_count,
        "dietary_requirements": summary.dietary_requirements,
        "adult_food_avoid": summary.adult_food_avoid,
        "voucher_menu_notes": summary.voucher_menu_notes,
    }
    if summary.food_ready.lower().startswith("ready 30") or summary.food_ready.lower().startswith("30 min"):
        initial["food_ready_choice"] = "after_30"
    elif summary.food_ready:
        initial["food_ready_choice"] = "earlier"
        initial["food_ready_time"] = _parse_time_value(summary.food_ready)
    else:
        initial["food_ready_choice"] = "after_30"
    adult_rows = list(summary.menu_items.filter(category=PartyMenuItem.Category.ADULT))
    adult_items = {item.item for item in adult_rows}
    adult_by_name = {item.item: item for item in adult_rows}
    kids_items = list(summary.menu_items.filter(category=PartyMenuItem.Category.KIDS))
    for field, choices in (
        ("adult_fryer", ADULT_FRYER_CHOICES),
        ("adult_starter", ADULT_STARTER_CHOICES),
        ("adult_pasta", ADULT_PASTA_CHOICES),
    ):
        initial[field] = next((value for value in _choice_values(choices) if value in adult_items), "")
    if any(item.startswith("Pizza (") for item in adult_items):
        initial["adult_main"] = "__four_pizzas__"
    else:
        initial["adult_main"] = next((value for value in _choice_values(ADULT_MAIN_CHOICES) if value in adult_items), "")

    package_burger_choices = package_burger_choices_for_location(summary.location.code)
    package_pizza_choices = package_pizza_choices_for_location(summary.location.code)
    for field, choices in (
        ("triple_fryer", TRIPLE_FRYER_CHOICES),
        ("triple_salad", TRIPLE_SALAD_CHOICES),
        ("triple_burger", package_burger_choices),
        ("triple_taco", TRIPLE_TACO_CHOICES),
        ("triple_pasta", TRIPLE_PASTA_CHOICES),
        ("triple_toast", TRIPLE_TOAST_CHOICES),
        ("triple_sushi", TRIPLE_SUSHI_CHOICES),
        ("private_sandwich", PRIVATE_SANDWICH_CHOICES),
    ):
        value = next((choice for choice in _choice_values(choices) if choice in adult_items), "")
        initial[field] = value
        if value and value in adult_by_name:
            initial[f"{field}_note"] = adult_by_name[value].notes
    pizza_names = {
        "Pizza (Margherita, 10-inch)": "Pizza (Margherita)",
        "Pizza (Pepperoni, 10-inch)": "Pizza (Pepperoni)",
        "Pizza (Vegetarian, 10-inch)": "Pizza (Vegetarian)",
        "Pizza (Cheese, 10-inch)": "Pizza (Cheese)",
        "Pizza (BBQ Chicken, 10-inch)": "Pizza (BBQ Chicken)",
        "Pizza (Meat lovers, 10-inch)": "Pizza (Meat lovers)",
    }
    for index, (pizza, _label) in enumerate(package_pizza_choices):
        row = adult_by_name.get(pizza) or adult_by_name.get(pizza_names[pizza])
        if row:
            initial[f"triple_pizza_{index}_qty"] = int(row.quantity) if row.quantity.isdigit() else 0
            initial["triple_pizza_note"] = row.notes
    fruit = adult_by_name.get("Seasonal fruit platter")
    drinks = adult_by_name.get("Soft drinks / juice") or adult_by_name.get("Refillable water")
    if fruit:
        initial["triple_fruit_note"] = fruit.notes
    if drinks:
        initial["triple_drinks_note"] = drinks.notes
        initial["voucher_drinks_note"] = drinks.notes

    kids_by_name = {item.item: item for item in kids_items}
    for prefix, choices in (
        ("kids_hot", KIDS_HOT_FOOD_CHOICES),
        ("kids_dessert", KIDS_DESSERT_CHOICES),
    ):
        for index, (value, _label) in enumerate(choices):
            item = kids_by_name.get(value)
            if item:
                initial[f"{prefix}_{index}_selected"] = True
                initial[f"{prefix}_{index}_qty"] = int(item.quantity) if item.quantity.isdigit() else None
    extra_by_name = {
        item.item: item for item in summary.menu_items.filter(category=PartyMenuItem.Category.EXTRA)
    }
    for index, (name, _price) in enumerate(EXTRA_MENU_OPTIONS):
        item = extra_by_name.get(name)
        if item:
            initial[f"extra_{index}_selected"] = True
            initial[f"extra_{index}_qty"] = int(item.quantity) if item.quantity.isdigit() else 1
    return initial


def _parse_time_value(value):
    from datetime import datetime

    cleaned = value.lower().replace("ready at", "").strip()
    for pattern in ("%H:%M", "%I:%M%p", "%I:%M %p"):
        try:
            return datetime.strptime(cleaned, pattern).time()
        except ValueError:
            continue
    return None


def _customer_menu_deadline(summary):
    matches = list(re.finditer(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", summary.party_time, re.IGNORECASE))
    hour = 0
    minute = 0
    meridiem = None
    if matches:
        first = matches[0]
        hour = int(first.group(1))
        minute = int(first.group(2) or 0)
        meridiem = first.group(3)
        if not meridiem:
            meridiem = next((match.group(3) for match in matches[1:] if match.group(3)), None)
        if meridiem:
            hour %= 12
            if meridiem.lower() == "pm":
                hour += 12
        if hour > 23 or minute > 59:
            hour = minute = 0
    party_start = timezone.make_aware(
        datetime.combine(summary.party_date, datetime.min.time()).replace(hour=hour, minute=minute),
        timezone.get_current_timezone(),
    )
    return party_start - timedelta(hours=24)


def _save_customer_menu(summary, cleaned):
    room_type = cleaned["room_type"]
    uses_voucher_menu = summary.location.code == Location.Code.CANBERRA and room_type in {
        PartySummary.RoomType.SINGLE_VOUCHER,
        PartySummary.RoomType.DOUBLE_LITE,
        PartySummary.RoomType.PRIVATE_2HOUR,
        PartySummary.RoomType.PRIVATE_3HOUR,
    }
    summary.party_date = cleaned["party_date"]
    summary.party_time = cleaned["party_time"]
    summary.owner_name = cleaned["owner_name"]
    summary.owner_number = cleaned["owner_number"]
    summary.room_type = cleaned["room_type"]
    summary.kids_count = cleaned["kids_count"]
    summary.adults_count = cleaned["adults_count"]
    summary.dietary_requirements = cleaned.get("dietary_requirements", "")
    summary.adult_food_avoid = cleaned.get("adult_food_avoid", "")
    summary.voucher_menu_notes = cleaned.get("voucher_menu_notes", "") if uses_voucher_menu else ""
    if cleaned["food_ready_choice"] == "after_30":
        summary.food_ready = "Ready 30 minutes after the party starts"
    else:
        summary.food_ready = f"Ready at {cleaned['food_ready_time'].strftime('%-I:%M %p')}"
    summary.customer_menu_submitted_at = timezone.now()
    summary.save(update_fields=(
        "party_date", "party_time", "owner_name", "owner_number", "room_type",
        "kids_count", "adults_count", "dietary_requirements", "adult_food_avoid", "voucher_menu_notes",
        "food_ready", "customer_menu_submitted_at", "updated_at",
    ))

    rows = []
    if summary.location.code == Location.Code.CANBERRA and room_type in {
        PartySummary.RoomType.SINGLE, PartySummary.RoomType.DOUBLE,
    }:
        adult_items = [
            ("1 platter (50pcs)", cleaned["adult_fryer"], cleaned.get("adult_food_avoid", "")),
            ("1 platter", "Seasonal fruit platter", cleaned.get("triple_fruit_note", "")),
            ("1 platter", cleaned["adult_starter"], ""),
        ]
        if room_type == PartySummary.RoomType.DOUBLE:
            if cleaned["adult_main"] == "__four_pizzas__":
                for index, (pizza, _label) in enumerate(TRIPLE_PIZZA_CHOICES):
                    quantity = cleaned.get(f"triple_pizza_{index}_qty") or 0
                    if quantity:
                        adult_items.append((str(quantity), pizza, cleaned.get("triple_pizza_note", "")))
            else:
                adult_items.append(("1 platter (12pcs)", cleaned["adult_main"], ""))
            adult_items.append(("1 bowl", cleaned["adult_pasta"], ""))
        drink_quantity = "1 jug" if room_type == PartySummary.RoomType.SINGLE else "2 jugs"
        adult_items.extend((
            (drink_quantity, "Soft drinks / juice", cleaned.get("triple_drinks_note", "")),
            ("1 jug", "Refillable water", ""),
        ))
        for position, (quantity, item, notes) in enumerate(adult_items):
            rows.append(PartyMenuItem(summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity=quantity, item=item, notes=notes, position=position))
    elif summary.location.code != Location.Code.CANBERRA:
        adult_items = [
            ("1 platter (50pcs)", cleaned["triple_fryer"], cleaned.get("triple_fryer_note", "")),
            ("1 platter", "Seasonal fruit platter", cleaned.get("triple_fruit_note", "")),
        ]
        package_pizza_choices = package_pizza_choices_for_location(summary.location.code)
        for index, (pizza, _label) in enumerate(package_pizza_choices):
            quantity = cleaned.get(f"triple_pizza_{index}_qty") or 0
            if quantity:
                adult_items.append((str(quantity), pizza, cleaned.get("triple_pizza_note", "")))
        if room_type != PartySummary.RoomType.SINGLE:
            adult_items.extend((
                ("1 bowl", cleaned["triple_salad"], cleaned.get("triple_salad_note", "")),
                ("1 platter (10pcs)", cleaned["triple_burger"], cleaned.get("triple_burger_note", "")),
            ))
        if room_type in {PartySummary.RoomType.TRIPLE, PartySummary.RoomType.PRIVATE}:
            adult_items.extend((
                ("1 platter (12pcs)", cleaned["triple_taco"], cleaned.get("triple_taco_note", "")),
                ("1 bowl", cleaned["triple_pasta"], cleaned.get("triple_pasta_note", "")),
            ))
        is_fountain_gate = summary.location.code == Location.Code.FOUNTAIN_GATE
        if room_type == PartySummary.RoomType.PRIVATE and not is_fountain_gate:
            adult_items.append((
                "1 platter (16pcs)", cleaned["private_sandwich"], cleaned.get("private_sandwich_note", ""),
            ))
        if room_type != PartySummary.RoomType.SINGLE and not (
            is_fountain_gate and room_type == PartySummary.RoomType.PRIVATE
        ):
            adult_items.append(
                ("1 platter (12pcs)", cleaned["triple_toast"], cleaned.get("triple_toast_note", "")),
            )
        if room_type in {PartySummary.RoomType.TRIPLE, PartySummary.RoomType.PRIVATE} and not is_fountain_gate:
            adult_items.append(
                ("1 platter", cleaned["triple_sushi"], cleaned.get("triple_sushi_note", "")),
            )
        drink_count = {
            PartySummary.RoomType.SINGLE: 1,
            PartySummary.RoomType.DOUBLE: 2,
            PartySummary.RoomType.TRIPLE: 6,
            PartySummary.RoomType.PRIVATE: 4 if is_fountain_gate else 8,
        }[room_type]
        drink_quantity = "1 jug" if drink_count == 1 else f"{drink_count} jugs"
        adult_items.extend((
            (drink_quantity, "Soft drinks / juice", cleaned.get("triple_drinks_note", "")),
            ("1 jug", "Refillable water", ""),
        ))
        for position, (quantity, item, notes) in enumerate(adult_items):
            rows.append(PartyMenuItem(summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity=quantity, item=item, notes=notes, position=position))

    kids_items = []
    kids_groups = [("kids_hot", KIDS_HOT_FOOD_CHOICES)]
    if summary.location.code == Location.Code.CANBERRA:
        kids_groups.append(("kids_dessert", KIDS_DESSERT_CHOICES))
    for prefix, choices in kids_groups:
        for index, (item, _label) in enumerate(choices):
            if cleaned.get(f"{prefix}_{index}_selected"):
                kids_items.append((str(cleaned[f"{prefix}_{index}_qty"]), item))
    kids_items.append((str(cleaned["kids_count"]), "Kids' size drink"))
    for position, (quantity, item) in enumerate(kids_items):
        rows.append(PartyMenuItem(summary=summary, category=PartyMenuItem.Category.KIDS,
            quantity=quantity, item=item, position=position))

    if uses_voucher_menu:
        drink_count = {
            PartySummary.RoomType.SINGLE_VOUCHER: 1,
            PartySummary.RoomType.DOUBLE_LITE: 2,
            PartySummary.RoomType.PRIVATE_2HOUR: 6,
            PartySummary.RoomType.PRIVATE_3HOUR: 6,
        }[room_type]
        drink_quantity = "1 jug" if drink_count == 1 else f"{drink_count} jugs"
        rows.extend((
            PartyMenuItem(
                summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity=drink_quantity, item="Soft drinks / juice",
                notes=cleaned.get("voucher_drinks_note", ""), position=100,
            ),
            PartyMenuItem(
                summary=summary, category=PartyMenuItem.Category.ADULT,
                quantity="1 jug", item="Refillable water", position=101,
            ),
        ))

    for index, (item, price) in enumerate(EXTRA_MENU_OPTIONS):
        if cleaned.get(f"extra_{index}_selected"):
            quantity = cleaned[f"extra_{index}_qty"]
            category = PartyMenuItem.Category.ADULT if uses_voucher_menu else PartyMenuItem.Category.EXTRA
            rows.append(PartyMenuItem(summary=summary, category=category,
                quantity=str(quantity), item=item,
                amount=Decimal(price) if uses_voucher_menu else Decimal(price) * quantity,
                position=index))
    summary.menu_items.all().delete()
    PartyMenuItem.objects.bulk_create(rows)


def _no_store(response):
    response["Cache-Control"] = "no-store, private"
    response["Referrer-Policy"] = "no-referrer"
    return response


# This anonymous form is protected by its unguessable per-party bearer token.
# Some embedded/in-app browsers submit it with Origin: null, which Django's
# origin check rejects even when the rendered CSRF token is valid.
@csrf_exempt
@require_http_methods(["GET", "POST"])
@transaction.atomic
def customer_menu(request, token):
    queryset = PartySummary.objects.select_related("location")
    if request.method == "POST":
        queryset = queryset.select_for_update()
    summary = get_object_or_404(queryset, customer_menu_token=token)
    menu_deadline = _customer_menu_deadline(summary)
    menu_locked = timezone.now() >= menu_deadline
    locked_submit_attempt = request.method == "POST" and menu_locked
    if request.method == "POST" and not menu_locked:
        form = CustomerMenuForm(request.POST, venue_code=summary.location.code)
        if form.is_valid():
            _save_customer_menu(summary, form.cleaned_data)
            return redirect("customer_menu_thanks", token=summary.customer_menu_token)
    else:
        form = CustomerMenuForm(initial=_customer_menu_initial(summary), venue_code=summary.location.code)
    response = render(request, "party_summaries/customer_menu.html", {
        "summary": summary,
        "form": form,
        "extra_menu_options": EXTRA_MENU_OPTIONS,
        "menu_deadline": menu_deadline,
        "menu_locked": menu_locked,
        "locked_submit_attempt": locked_submit_attempt,
        "is_canberra": summary.location.code == Location.Code.CANBERRA,
        "is_fountain_gate": summary.location.code == Location.Code.FOUNTAIN_GATE,
    })
    return _no_store(response)


@require_http_methods(["GET"])
def customer_menu_thanks(request, token):
    summary = get_object_or_404(PartySummary.objects.select_related("location"), customer_menu_token=token)
    return _no_store(render(request, "party_summaries/customer_menu_thanks.html", {"summary": summary}))


@login_required
def party_summary_delete(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    if request.method == "POST":
        owner_name = summary.owner_name
        summary.delete()
        messages.success(request, f"Party summary for {owner_name} was deleted.")
        return redirect("party_summary_list")
    return render(request, "party_summaries/delete.html", {"summary": summary})


@login_required
@require_POST
def party_summary_toggle_confirmed(request, summary_id):
    if request.user.role != User.Role.ADMIN:
        raise Http404
    summary = _visible_or_404(request.user, summary_id)
    summary.confirmed = not summary.confirmed
    summary.save(update_fields=("confirmed", "updated_at"))
    messages.success(request, "Party marked as confirmed." if summary.confirmed else "Party confirmation removed.")
    return redirect("party_summary_edit", summary_id=summary.id)


@login_required
def party_summary_decoration(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    if not summary.decoration_example:
        raise Http404
    response = FileResponse(
        BytesIO(bytes(summary.decoration_example)),
        content_type=summary.decoration_example_content_type,
        filename=summary.decoration_example_name or "decoration-example",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def party_summary_decoration_reference(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    if not summary.decoration_reference:
        raise Http404
    response = FileResponse(
        BytesIO(bytes(summary.decoration_reference)),
        content_type=summary.decoration_reference_content_type,
        filename=summary.decoration_reference_name or "decoration-example",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def party_summary_invoice(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    if not summary.invoice_file:
        raise Http404
    response = FileResponse(
        BytesIO(bytes(summary.invoice_file)),
        content_type=summary.invoice_file_content_type or "application/octet-stream",
        filename=summary.invoice_file_name or "invoice",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def party_summary_pdf(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    summary = PartySummary.objects.prefetch_related("menu_items").get(id=summary.id)
    pdf_buffer = build_party_summary_pdf(summary)
    filename = f"party-summary-{summary.party_date.isoformat()}-{summary.owner_name}".lower()
    filename = "".join(character if character.isalnum() or character in "-_" else "-" for character in filename)
    response = FileResponse(pdf_buffer, content_type="application/pdf", as_attachment=True, filename=f"{filename}.pdf")
    return response


@login_required
def party_summary_invoice_pdf(request, summary_id):
    summary = _visible_or_404(request.user, summary_id)
    summary = PartySummary.objects.prefetch_related("menu_items", "bill_items").get(id=summary.id)
    pdf_buffer = build_invoice_summary_pdf(summary)
    filename = f"invoice-summary-{summary.party_date.isoformat()}-{summary.owner_name}".lower()
    filename = "".join(character if character.isalnum() or character in "-_" else "-" for character in filename)
    return FileResponse(pdf_buffer, content_type="application/pdf", as_attachment=True, filename=f"{filename}.pdf")


@login_required
def party_summary_confirmation_email(request, summary_id):
    """Build a copy-ready confirmation email from the current live summary."""
    summary = _visible_or_404(request.user, summary_id)
    summary = (
        PartySummary.objects.select_related("location", "created_by")
        .prefetch_related("menu_items", "bill_items")
        .get(id=summary.id)
    )
    menu_items = list(summary.menu_items.all())
    for item in menu_items:
        # Staff summaries historically stored quantities such as "1 platter"
        # and "2 jugs". Customer emails use the cleaner "1 ×" / "2 ×" style.
        match = re.match(r"\s*(\d+(?:\.\d+)?)", item.quantity or "")
        item.email_quantity = match.group(1) if match else (item.quantity or "1")
    context = {
        "summary": summary,
        "adult_items": [item for item in menu_items if item.category == PartyMenuItem.Category.ADULT],
        "kids_items": [item for item in menu_items if item.category == PartyMenuItem.Category.KIDS],
        "extra_items": [item for item in menu_items if item.category == PartyMenuItem.Category.EXTRA],
        "bill_items": list(summary.bill_items.all()),
    }
    return render(request, "party_summaries/confirmation_email.html", context)


@login_required
def party_summary_weekly_pdf(request, location_code, week_start):
    try:
        week_start_date = datetime.strptime(week_start, "%Y-%m-%d").date()
    except ValueError as error:
        raise Http404 from error
    if week_start_date.weekday() != 0:
        raise Http404
    location = get_object_or_404(Location, code=location_code)
    summaries = list(
        summaries_visible_to(request.user)
        .filter(
            location=location,
            party_date__gte=week_start_date,
            party_date__lte=week_start_date + timedelta(days=6),
        )
        .prefetch_related("menu_items", "bill_items")
        .order_by("party_date", "party_time", "owner_name")
    )
    if not summaries:
        raise Http404
    pdf_buffer = build_party_summaries_pdf(summaries)
    filename = f"party-summaries-{location.code}-week-{week_start_date.isoformat()}.pdf"
    return FileResponse(pdf_buffer, content_type="application/pdf", as_attachment=True, filename=filename)


@login_required
def party_summary_weekly_invoice_pdf(request, location_code, week_start):
    try:
        week_start_date = datetime.strptime(week_start, "%Y-%m-%d").date()
    except ValueError as error:
        raise Http404 from error
    if week_start_date.weekday() != 0:
        raise Http404
    location = get_object_or_404(Location, code=location_code)
    summaries = list(
        summaries_visible_to(request.user)
        .filter(
            location=location,
            party_date__gte=week_start_date,
            party_date__lte=week_start_date + timedelta(days=6),
        )
        .defer("invoice_file")
        .prefetch_related("menu_items", "bill_items")
        .order_by("party_date", "party_time", "owner_name")
    )
    if not summaries:
        raise Http404
    pdf_buffer = build_invoice_summaries_pdf(summaries)
    filename = f"invoice-summaries-{location.code}-week-{week_start_date.isoformat()}.pdf"
    return FileResponse(pdf_buffer, content_type="application/pdf", as_attachment=True, filename=filename)
