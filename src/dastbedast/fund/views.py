"""Custom back-office pages on top of the admin: payout tick-list, deferral tool, surplus-alert snooze."""

from __future__ import annotations

from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from dastbedast.core import ledger
from dastbedast.core.identity import mask_iban
from dastbedast.core.jalali import JMonth
from dastbedast.core.money import format_tomans

from . import reminders, services
from .forms import JalaliDateFormField, JalaliDateTimeFormField
from .models import FundAccount


def item_row(item: services.PayoutItem) -> dict[str, Any]:
    return {
        "key": item.key,
        "pk": item.agreement.pk,
        "person": item.agreement.person,
        "kind": "پرداخت وام" if item.kind is ledger.Kind.DISBURSEMENT else "بازپرداخت به وام‌دهنده",
        "amount": format_tomans(item.amount),
        "iban": mask_iban(item.account.iban) if item.account else "—",
    }


class PayoutForm(forms.Form):
    fund_account = forms.ModelChoiceField(label="از حساب صندوق", queryset=FundAccount.objects.filter(is_active=True))
    occurred_at = JalaliDateTimeFormField(label="زمان پرداخت")
    confirm_now = forms.BooleanField(label="همین حالا تأیید شود", required=False, initial=True)
    notify = forms.BooleanField(
        label="به وام‌دهندگان پیام «واریز شد» فرستاده شود", required=False, help_text="فقط برای ردیف‌های تأییدشده."
    )


def payouts_view(request: HttpRequest) -> HttpResponse:
    """«پرداخت انجام شد» by ticking rows of the month's payout list (PLAN §5.2)."""
    if not request.user.has_perm("fund.add_transaction"):
        raise PermissionDenied
    month = JMonth.of(services.today())
    accounts = FundAccount.objects.filter(is_active=True)
    initial = {"occurred_at": timezone.now(), "fund_account": accounts.first() if accounts.count() == 1 else None}
    form = PayoutForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        if data["confirm_now"] and not request.user.has_perm("fund.change_transaction"):
            messages.error(request, "اجازه تأیید تراکنش ندارید.")
        else:
            try:
                results = services.record_payouts(
                    request.POST.getlist("row"),
                    data["fund_account"],
                    data["occurred_at"],
                    request.user,
                    data["confirm_now"],
                )
            except services.ServiceError as exc:
                messages.error(request, str(exc))
            else:
                for result in results:
                    for warning in result.warnings:
                        messages.warning(request, warning)
                    if data["notify"]:
                        reminders.notify_payout(result.transaction, request.user)
                state = "ثبت و تأیید شد" if data["confirm_now"] else "به‌صورت پیش‌نویس ثبت شد"
                messages.success(request, f"{len(results)} پرداخت {state}.")
                return HttpResponseRedirect(reverse("fund_payouts"))
    items = services.payout_items(month)
    context = {
        **admin.site.each_context(request),
        "title": f"لیست پرداخت ماه {month}",
        "form": form,
        "rows": [item_row(i) for i in items],
        "total": format_tomans(sum(i.amount for i in items)),
        "picked": request.POST.getlist("row"),
    }
    return render(request, "fund/payouts.html", context)


class SnoozeForm(forms.Form):
    until = JalaliDateFormField(label="تا تاریخ")


@require_POST
def surplus_snooze_view(request: HttpRequest) -> HttpResponse:
    """§4.3(b): hide the surplus alert until a date, or («do=end») show it again now."""
    if not request.user.has_perm("fund.add_surplussnooze"):
        raise PermissionDenied
    form = SnoozeForm(request.POST)
    if request.POST.get("do") == "end":
        services.end_surplus_snooze(request.user)
        messages.success(request, "هشدار مازاد دوباره فعال شد.")
    elif not form.is_valid():
        messages.error(request, "تاریخ را به شکل ۱۴۰۵/۰۷/۱۰ وارد کنید.")
    else:
        try:
            services.snooze_surplus(form.cleaned_data["until"], request.user)
        except services.ServiceError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "هشدار مازاد تا آن تاریخ نشان داده نمی‌شود.")
    return HttpResponseRedirect(reverse("fund_dashboard"))


class DeferralForm(forms.Form):
    months = forms.IntegerField(label="چند ماه عقب برود", min_value=1, max_value=24, initial=1)
    reason = forms.CharField(label="دلیل", max_length=300, required=False, help_text="برای ثبت تعویق لازم است.")
    notify = forms.BooleanField(label="به وام‌دهندگان انتخاب‌شده پیام تعویق فرستاده شود", required=False)


def _month(text: str | None) -> JMonth | None:
    try:
        year, month = (text or "").split("-")
        return JMonth(int(year), int(month))
    except ValueError:
        return None


def deferral_view(request: HttpRequest) -> HttpResponse:
    """Deferral tool (PLAN §4.1): pick lenders to push later and see the projection before saving."""
    if not request.user.has_perm("fund.change_agreement"):
        raise PermissionDenied
    on = services.today()
    knobs = {"horizon": settings.FUND_FORECAST_HORIZON, "margin": settings.FUND_SAFETY_MARGIN}
    before = services.monthly_forecast(on, **knobs)
    month = _month(request.GET.get("month")) or (before.shortfall_months or [JMonth.of(on)])[0]
    items = services.lender_payouts(month)
    picked = request.POST.getlist("row")
    form = DeferralForm(request.POST or None)
    after = None
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        chosen = [i.agreement for i in items if str(i.agreement.pk) in picked]
        if not chosen:
            messages.error(request, "هیچ ردیفی انتخاب نشده است.")
        elif request.POST.get("do") == "apply":
            try:
                services.defer_many(chosen, data["months"], data["reason"], request.user)
            except services.ServiceError as exc:
                messages.error(request, str(exc))
            else:
                if data["notify"]:
                    for agreement in chosen:
                        reminders.notify_deferral(agreement, request.user)
                messages.success(request, f"بازپرداخت {len(chosen)} وام‌دهنده {data['months']} ماه به تعویق افتاد.")
                return HttpResponseRedirect(reverse("fund_deferral"))
        else:
            after = services.monthly_forecast(on, **knobs, deferrals={a.pk: data["months"] for a in chosen})

    def shortfall(forecast: Any) -> str:
        return "، ".join(str(m) for m in forecast.shortfall_months) or "ندارد"

    context = {
        **admin.site.each_context(request),
        "title": "ابزار تعویق بازپرداخت وام‌دهندگان",
        "form": form,
        "month": str(month),
        "months": [{"label": str(r.month), "param": f"{r.month.year}-{r.month.month:02d}"} for r in before.rows],
        "rows": [item_row(i) for i in items],
        "picked": picked,
        "preview": after is not None,
        "forecast_rows": [
            {
                "month": str(b.month),
                "out": format_tomans(b.expected_out),
                "cash": format_tomans(b.projected_cash),
                "out_after": format_tomans(a.expected_out) if a else "",
                "cash_after": format_tomans(a.projected_cash) if a else "",
                "negative": (a or b).projected_cash < 0,
            }
            for b, a in zip(before.rows, after.rows if after else [None] * len(before.rows), strict=True)
        ],
        "shortfall": shortfall(before),
        "shortfall_after": shortfall(after) if after else "",
        "free": format_tomans(before.free_to_lend),
        "free_after": format_tomans(after.free_to_lend) if after else "",
    }
    return render(request, "fund/deferral.html", context)
