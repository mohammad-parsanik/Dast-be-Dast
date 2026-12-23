"""Back-office screens. Every money-changing button calls ``services``; nothing writes money models directly."""

from __future__ import annotations

from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Case, F, QuerySet, Value, When
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from simple_history.admin import SimpleHistoryAdmin

from dastbedast.core import ledger
from dastbedast.core import schedule as sch
from dastbedast.core.identity import mask_iban, mask_phone
from dastbedast.core.jalali import JMonth, format_jalali
from dastbedast.core.money import format_tomans
from dastbedast.core.sms import SmsParseError, dedupe_key, parse_sms

from . import reminders, services
from .forms import JalaliDateFormField, TomanAmountField
from .models import (
    Adjustment,
    Agreement,
    BankAccount,
    FundAccount,
    LoanRequest,
    MessageTemplate,
    Person,
    Reminder,
    ScheduleVersion,
    SurplusSnooze,
    Transaction,
)

K = ledger.Kind


def tomans(value: int | None) -> str:
    return "—" if value is None else format_tomans(value)


def jdate(value: Any) -> str:
    if value is None:
        return "—"
    if hasattr(value, "date"):
        value = timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    return format_jalali(value)


def run_service(request: HttpRequest, fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call a service and turn rule violations into an admin error message."""
    try:
        result = fn(*args, **kwargs)
    except services.ServiceError as exc:
        messages.error(request, str(exc))
        return None
    for warning in getattr(result, "warnings", []):
        messages.warning(request, warning)
    return result


# --- people -------------------------------------------------------------------------------------------


class BankAccountInline(admin.TabularInline):
    model = BankAccount
    extra = 0
    fields = ("iban", "holder_name", "is_active")


@admin.register(Person)
class PersonAdmin(SimpleHistoryAdmin):
    list_display = ("name", "masked_phone", "referrer", "referrer_approved", "muted")
    list_filter = ("muted",)
    search_fields = ("name", "referrer_text")
    autocomplete_fields = ("referred_by",)
    readonly_fields = ("referrer_approved_at", "referrer_approved_by")
    inlines = [BankAccountInline]

    @admin.display(description="موبایل")
    def masked_phone(self, obj: Person) -> str:
        return mask_phone(obj.phone) if obj.phone else "—"

    @admin.display(description="معرف")
    def referrer(self, obj: Person) -> str:
        return str(obj.referred_by or obj.referrer_text or "—")

    @admin.display(description="معرف تأییدشده", boolean=True)
    def referrer_approved(self, obj: Person) -> bool:
        return obj.referrer_approved


@admin.register(FundAccount)
class FundAccountAdmin(SimpleHistoryAdmin):
    list_display = ("label", "bank", "account_hint", "is_active", "balance")

    @admin.display(description="مانده طبق دفتر (تومان)")
    def balance(self, obj: FundAccount) -> str:
        return tomans(services.account_balance(obj))


# --- agreements ---------------------------------------------------------------------------------------


class ScheduleForm(forms.Form):
    ACTIONS = [
        ("defer", "تعویق همه اقساط باقی‌مانده"),
        ("equal", "تقسیم مانده به اقساط مساوی"),
        ("balloon", "یکجا در یک ماه مشخص (مثلاً تاریخ دور توافق‌شده)"),
        ("custom", "جدول دلخواه (تاریخ و مبلغ هر قسط)"),
    ]
    action = forms.ChoiceField(label="نوع تغییر", choices=ACTIONS)
    months = forms.IntegerField(label="تعداد ماه (تعویق) / تعداد قسط", min_value=1, initial=1, required=False)
    first_due = JalaliDateFormField(
        label="اولین سررسید (یا سررسید یکجا)", required=False, help_text="سررسید، آخرین روز همان ماه ثبت می‌شود."
    )
    rows = forms.CharField(
        label="ردیف‌های جدول دلخواه",
        required=False,
        widget=forms.Textarea(attrs={"rows": 8, "dir": "ltr", "placeholder": "1405/09/30 2,000,000"}),
        help_text="هر سطر یک قسط: تاریخ شمسی، فاصله، مبلغ به تومان. جمع ردیف‌ها باید برابر مانده باشد.",
    )
    reason = forms.CharField(label="دلیل", max_length=300)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        action = data.get("action")
        if action in ("defer", "equal") and not data.get("months") and "months" not in self.errors:
            self.add_error("months", "تعداد لازم است.")
        if action == "custom":
            try:
                data["items"] = sch.parse_rows(data.get("rows", ""))
            except sch.RowError as exc:
                self.add_error(
                    "rows", f"سطر {exc.line} درست نیست: یک تاریخ شمسی غیرتکراری و یک مبلغ مثبت به تومان بنویسید."
                )
            else:
                if not data["items"]:
                    self.add_error("rows", "دست‌کم یک ردیف لازم است.")
        return data


class AdjustForm(forms.Form):
    amount = TomanAmountField(label="مبلغ")
    reason = forms.CharField(label="دلیل", max_length=300)


@admin.register(Agreement)
class AgreementAdmin(SimpleHistoryAdmin):
    list_display = ("id", "person", "kind", "status", "principal_t", "outstanding_t", "standing", "opened")
    list_filter = ("kind", "status", "subordinated")
    search_fields = ("person__name",)
    autocomplete_fields = ("person",)
    fields = (
        "person",
        "kind",
        "principal",
        "subordinated",
        "opened_on",
        "pledge_months",
        "status",
        "notes",
        "schedule_table",
        "tools",
    )

    def get_fields(self, request: HttpRequest, obj: Agreement | None = None) -> Any:
        if obj is not None and obj.status != Agreement.Status.PENDING:
            return [("opened" if f == "opened_on" else f) for f in self.fields]
        return self.fields

    def get_readonly_fields(self, request: HttpRequest, obj: Agreement | None = None) -> Any:
        readonly = ["status", "schedule_table", "tools", "opened"]
        if obj is not None and obj.status != Agreement.Status.PENDING and not request.user.is_superuser:
            readonly.extend(Agreement.CORE_FIELDS)
        return readonly

    def save_model(self, request: HttpRequest, obj: Agreement, form: Any, change: bool) -> None:
        if not change:
            obj.created_by = request.user
            if obj.kind == Agreement.Kind.PLEDGE:
                obj.status = Agreement.Status.ACTIVE
        super().save_model(request, obj, form, change)

    @admin.display(description="مبلغ")
    def principal_t(self, obj: Agreement) -> str:
        return tomans(obj.principal)

    @admin.display(description="مانده")
    def outstanding_t(self, obj: Agreement) -> str:
        return tomans(services.outstanding(obj)) if obj.kind != Agreement.Kind.PLEDGE else "—"

    @admin.display(description="شروع")
    def opened(self, obj: Agreement) -> str:
        return jdate(obj.opened_on)

    @admin.display(description="وضعیت پرداخت")
    def standing(self, obj: Agreement) -> str:
        if obj.kind != Agreement.Kind.LOAN or obj.status != Agreement.Status.ACTIVE:
            return "—"
        labels = {"current": "مرتب", "follow_up": "پیگیری", "review": "بررسی"}
        return labels[sch.standing(obj.plan(), services.paid_total(obj), services.today())]

    @admin.display(description="جدول اقساط فعال")
    def schedule_table(self, obj: Agreement | None) -> str:
        if obj is None or obj.pk is None:
            return "—"
        version = obj.active_version
        if version is None:
            return "بدون جدول" + (" (آخر از همه)" if obj.subordinated else "")
        rows = sch.cover(version.plan(), services.paid_total(obj))
        body = format_html_join(
            "",
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>",
            ((c.seq, jdate(c.due_date), tomans(c.amount), tomans(c.paid)) for c in rows),
        )
        return format_html(
            "<p>نسخه {} — {}</p><table><tr><th>#</th><th>سررسید</th><th>مبلغ</th><th>پرداخت‌شده</th></tr>{}</table>",
            version.number,
            version.reason,
            body,
        )

    @admin.display(description="ابزارها")
    def tools(self, obj: Agreement | None) -> str:
        if obj is None or obj.pk is None or obj.status != Agreement.Status.ACTIVE or obj.kind == "pledge":
            return "—"
        links = [(reverse("admin:fund_agreement_schedule", args=[obj.pk]), "تغییر جدول / تعویق")]
        adjust_label = "سوخت" if obj.kind == Agreement.Kind.LOAN else "تبدیل به اهدا"
        links.append((reverse("admin:fund_agreement_adjust", args=[obj.pk]), adjust_label))
        return format_html_join(" | ", '<a href="{}">{}</a>', links)

    def get_urls(self) -> list[Any]:
        return [
            path(
                "<int:pk>/schedule/",
                self.admin_site.admin_view(self.schedule_view),
                name="fund_agreement_schedule",
            ),
            path("<int:pk>/adjust/", self.admin_site.admin_view(self.adjust_view), name="fund_agreement_adjust"),
            *super().get_urls(),
        ]

    def _form_page(self, request: HttpRequest, obj: Agreement, form: forms.Form, title: str) -> HttpResponse:
        context = {**self.admin_site.each_context(request), "title": title, "form": form, "object": obj}
        return render(request, "fund/form_page.html", context)

    def schedule_view(self, request: HttpRequest, pk: int) -> HttpResponse:
        obj = get_object_or_404(Agreement, pk=pk)
        if not self.has_change_permission(request, obj):
            return HttpResponseRedirect(reverse("admin:index"))
        unpaid = services.outstanding(obj)
        tail = sch.unpaid_part(obj.plan(), services.paid_total(obj))
        rows = "\n".join(f"{format_jalali(p.due_date)} {format_tomans(p.amount)}" for p in tail)
        form = ScheduleForm(request.POST or None, initial={"rows": rows})
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            try:
                if data["action"] == "defer":
                    services.defer(obj, data["months"], data["reason"], request.user)
                elif data["action"] == "custom":
                    total = sum(amount for _, amount in data["items"])
                    if total != unpaid:
                        raise services.ServiceError(
                            f"جمع ردیف‌ها {tomans(total)} تومان است ولی مانده قرارداد {tomans(unpaid)} تومان."
                        )
                    services.revise_schedule(obj, sch.custom(unpaid, data["items"]), data["reason"], request.user)
                else:
                    if data["first_due"] is None or unpaid <= 0:
                        raise services.ServiceError("اولین سررسید لازم است و قرارداد باید مانده داشته باشد.")
                    month = JMonth.of(data["first_due"])
                    if data["action"] == "equal":
                        tail = sch.equal(unpaid, data["months"], month)
                    else:
                        tail = sch.balloon(unpaid, month, 0)
                    services.revise_schedule(obj, tail, data["reason"], request.user)
            except (services.ServiceError, sch.ScheduleError) as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "جدول جدید ثبت شد.")
                return HttpResponseRedirect(reverse("admin:fund_agreement_change", args=[pk]))
        return self._form_page(request, obj, form, f"تغییر جدول — {obj} — مانده {tomans(unpaid)} تومان")

    def adjust_view(self, request: HttpRequest, pk: int) -> HttpResponse:
        obj = get_object_or_404(Agreement, pk=pk)
        if not self.has_change_permission(request, obj):
            return HttpResponseRedirect(reverse("admin:index"))
        kind = Adjustment.Kind.WRITE_OFF if obj.kind == Agreement.Kind.LOAN else Adjustment.Kind.TO_DONATION
        form = AdjustForm(request.POST or None, initial={"amount": services.outstanding(obj)})
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            if run_service(request, services.adjust, obj, kind, data["amount"], data["reason"], request.user):
                messages.success(request, "ثبت شد.")
                return HttpResponseRedirect(reverse("admin:fund_agreement_change", args=[pk]))
        return self._form_page(request, obj, form, f"{kind.label} — {obj}")


class InstallmentInline(admin.TabularInline):
    from .models import Installment

    model = Installment
    extra = 0
    can_delete = False
    readonly_fields = ("due_date", "amount")

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    """History records created by services; never edited by hand."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(ScheduleVersion)
class ScheduleVersionAdmin(ReadOnlyAdmin):
    list_display = ("agreement", "number", "is_active", "reason", "created_by", "created_at")
    list_filter = ("is_active",)
    inlines = [InstallmentInline]


@admin.register(Adjustment)
class AdjustmentAdmin(ReadOnlyAdmin):
    list_display = ("agreement", "kind", "amount_t", "reason", "created_by", "created_at")

    @admin.display(description="مبلغ")
    def amount_t(self, obj: Adjustment) -> str:
        return tomans(obj.amount)


@admin.register(SurplusSnooze)
class SurplusSnoozeAdmin(ReadOnlyAdmin):
    """History of the dashboard's snooze button."""

    list_display = ("until_j", "created_by", "created_at")

    @admin.display(description="تا تاریخ", ordering="until")
    def until_j(self, obj: SurplusSnooze) -> str:
        return jdate(obj.until)


# --- transactions -------------------------------------------------------------------------------------


class TransactionForm(forms.ModelForm):
    paste = forms.CharField(
        label="متن پیامک بانک",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5, "dir": "rtl"}),
        help_text="اگر پیامک را اینجا بچسبانید، مبلغ، زمان، مانده و حساب از آن خوانده می‌شود.",
    )
    subordinated = forms.BooleanField(label="آخر از همه پرداخت شود", required=False, help_text="فقط برای قرض‌دهی جدید.")
    confirm_now = forms.BooleanField(label="همین حالا تأیید شود", required=False)

    class Meta:
        model = Transaction
        fields = (
            "paste",
            "kind",
            "fund_account",
            "amount",
            "occurred_at",
            "balance_after",
            "person",
            "agreement",
            "note",
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name in ("amount", "occurred_at", "fund_account"):
            if name in self.fields:
                self.fields[name].required = False

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        text = data.get("paste", "").strip()
        if text:
            try:
                parsed = parse_sms(text, services.today())
            except SmsParseError as exc:
                raise forms.ValidationError("پیامک شناخته نشد؛ مقادیر را دستی وارد کنید.") from exc
            data["amount"] = data.get("amount") or parsed.amount
            if parsed.occurred_at and not data.get("occurred_at"):
                data["occurred_at"] = timezone.make_aware(parsed.occurred_at)
            if data.get("balance_after") is None:
                data["balance_after"] = parsed.balance
            if not data.get("fund_account"):
                data["fund_account"] = services.match_fund_account(parsed)
            kind = data.get("kind")
            if parsed.direction and kind and ledger.is_incoming(ledger.Kind(kind)) != (parsed.direction == "in"):
                self.add_error("kind", "جهت پیامک با نوع تراکنش نمی‌خواند.")
            key = dedupe_key(parsed.bank, parsed.amount, parsed.occurred_at, parsed.balance)
            if Transaction.objects.filter(dedupe_hash=key).exclude(pk=self.instance.pk).exists():
                raise forms.ValidationError("این پیامک قبلاً ثبت شده است.")
            self.instance.dedupe_hash = key
            self.instance.raw_sms = text
        for name, label in (("amount", "مبلغ"), ("occurred_at", "زمان"), ("fund_account", "حساب صندوق")):
            if not data.get(name):
                self.add_error(name if name in self.fields else None, f"{label} لازم است.")
        kind = data.get("kind")
        needs_person = kind in (K.DEPOSIT, K.DISBURSEMENT, K.INSTALLMENT, K.PAYOUT)
        if needs_person and not data.get("person") and data.get("amount"):
            hints = ""
            if kind == K.INSTALLMENT:
                found = services.suggest_people(data["amount"])
                hints = "، ".join(f"{p} (قرارداد #{a.pk})" for p, a, _ in found[:5])
            self.add_error("person", "شخص را انتخاب کنید." + (f" پیشنهاد: {hints}" if hints else ""))
        if kind == K.DISBURSEMENT and not data.get("agreement"):
            self.add_error("agreement", "قرارداد وام تأییدشده را انتخاب کنید.")
        return data


class AllocationInline(admin.TabularInline):
    from .models import Allocation

    model = Allocation
    extra = 0
    can_delete = False
    readonly_fields = ("agreement", "amount")

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class ReverseForm(forms.Form):
    reason = forms.CharField(label="دلیل برگشت", max_length=300)


@admin.register(Transaction)
class TransactionAdmin(SimpleHistoryAdmin):
    form = TransactionForm
    list_display = ("id", "when", "kind", "amount_t", "person", "status", "reversal_mark", "fund_account")
    list_filter = ("status", "kind", "fund_account")
    search_fields = ("person__name", "note")
    autocomplete_fields = ("person", "agreement")
    actions = ["confirm_selected", "reverse_selected", "notify_payout"]
    inlines = [AllocationInline]

    def get_fields(self, request: HttpRequest, obj: Transaction | None = None) -> Any:
        if obj is not None and obj.is_confirmed:
            return (
                "kind",
                "direction",
                "fund_account",
                "amount_t",
                "when",
                "balance_t",
                "person",
                "agreement",
                "note",
                "status",
                "reverses",
                "created_by",
                "confirmed_by",
                "confirmed",
                "raw_sms",
            )
        fields = list(TransactionForm.Meta.fields)
        fields.insert(fields.index("agreement") + 1, "subordinated")
        return [*fields, "confirm_now"]

    def get_readonly_fields(self, request: HttpRequest, obj: Transaction | None = None) -> Any:
        if obj is not None and obj.is_confirmed:
            return self.get_fields(request, obj)
        return ()

    def has_delete_permission(self, request: HttpRequest, obj: Transaction | None = None) -> bool:
        if obj is not None and obj.is_confirmed:
            return False  # use a reversal instead (CLAUDE.md)
        return super().has_delete_permission(request, obj)

    def save_model(self, request: HttpRequest, obj: Transaction, form: Any, change: bool) -> None:
        data = form.cleaned_data
        for name in ("amount", "occurred_at", "balance_after", "fund_account"):
            setattr(obj, name, data.get(name))
        if not change:
            obj.created_by = request.user
        if obj.kind == K.DEPOSIT and obj.agreement_id is None and obj.person_id is not None:
            obj.agreement = Agreement.objects.create(
                person=obj.person,
                kind=Agreement.Kind.DEPOSIT,
                principal=obj.amount,
                subordinated=data.get("subordinated", False),
                created_by=request.user,
            )
        super().save_model(request, obj, form, change)
        if data.get("confirm_now") and run_service(request, services.confirm, obj, request.user):
            messages.success(request, "تراکنش تأیید شد.")

    @admin.display(description="زمان", ordering="occurred_at")
    def when(self, obj: Transaction) -> str:
        local = timezone.localtime(obj.occurred_at)
        return f"{jdate(local.date())} {local:%H:%M}"

    @admin.display(description="مبلغ (تومان)", ordering="amount")
    def amount_t(self, obj: Transaction) -> str:
        return ("+" if obj.direction == "in" else "−") + tomans(obj.amount)

    @admin.display(description="زمان تأیید")
    def confirmed(self, obj: Transaction) -> str:
        if obj.confirmed_at is None:
            return "—"
        local = timezone.localtime(obj.confirmed_at)
        return f"{jdate(local.date())} {local:%H:%M}"

    @admin.display(description="مانده طبق بانک (تومان)")
    def balance_t(self, obj: Transaction) -> str:
        return tomans(obj.balance_after)

    @admin.display(description="برگشت")
    def reversal_mark(self, obj: Transaction) -> str:
        if obj.is_reversal:
            return f"برگشتِ #{obj.reverses_id}"
        return "برگشت خورده" if hasattr(obj, "reversal") else ""

    @admin.action(description="تأیید تراکنش‌های انتخاب‌شده", permissions=["change"])
    def confirm_selected(self, request: HttpRequest, queryset: QuerySet[Transaction]) -> None:
        count = 0
        for tx in queryset.filter(status=Transaction.Status.DRAFT).order_by("occurred_at"):
            if run_service(request, services.confirm, tx, request.user):
                count += 1
        if count:
            messages.success(request, f"{count} تراکنش تأیید شد.")

    @admin.action(description="پیام «واریز شد» به وام‌دهنده", permissions=["change"])
    def notify_payout(self, request: HttpRequest, queryset: QuerySet[Transaction]) -> None:
        count = sum(bool(reminders.notify_payout(tx, request.user)) for tx in queryset)
        messages.info(request, f"{count} پیام در صف ارسال قرار گرفت (فقط بازپرداخت‌های تأییدشده، هر کدام یک بار).")

    @admin.action(description="برگشت تراکنش‌های انتخاب‌شده…", permissions=["change"])
    def reverse_selected(self, request: HttpRequest, queryset: QuerySet[Transaction]) -> HttpResponse | None:
        form = ReverseForm(request.POST if "reason" in request.POST else None)
        if form.is_valid():
            count = 0
            for tx in queryset:
                if run_service(request, services.reverse, tx, form.cleaned_data["reason"], request.user):
                    count += 1
            if count:
                messages.success(request, f"{count} تراکنش برگشت خورد.")
            return None
        context = {
            **self.admin_site.each_context(request),
            "title": "برگشت تراکنش",
            "form": form,
            "queryset": queryset,
            "action": "reverse_selected",
            "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
        }
        return render(request, "fund/reverse_confirm.html", context)


# --- loan requests ------------------------------------------------------------------------------------


@admin.register(LoanRequest)
class LoanRequestAdmin(SimpleHistoryAdmin):
    list_display = (
        "id",
        "place",
        "person",
        "requested_t",
        "approved_t",
        "purpose",
        "repayment_choice",
        "status",
        "created",
    )
    list_filter = ("status", "purpose")
    search_fields = ("person__name",)
    autocomplete_fields = ("person",)
    readonly_fields = ("agreement",)
    actions = [
        "mark_contacting",
        "approve_referrer",
        "approve",
        "reject",
        "move_first",
        "move_up",
        "move_down",
        "move_last",
    ]

    def get_ordering(self, request: HttpRequest) -> Any:
        """The approval queue in its manual order, then everything already decided, newest first."""
        waiting = When(status__in=LoanRequest.IN_QUEUE, then=Value(0))
        position = When(status__in=LoanRequest.IN_QUEUE, then=F("queue_position"))
        arrival = When(status__in=LoanRequest.IN_QUEUE, then=F("created_at"))
        return [
            Case(waiting, default=Value(1)).asc(),
            Case(position).asc(nulls_last=True),
            Case(arrival).asc(nulls_last=True),
            "-created_at",
        ]

    @admin.display(description="صف")
    def place(self, obj: LoanRequest) -> str:
        pks = list(services.loan_queue().values_list("pk", flat=True))
        return str(pks.index(obj.pk) + 1) if obj.pk in pks else "—"

    def _move(self, request: HttpRequest, queryset: QuerySet[LoanRequest], to: Any) -> None:
        if run_service(request, services.move_requests, list(queryset), to, request.user):
            messages.success(request, "ترتیب صف تغییر کرد.")

    @admin.action(description="صف: انتقال به ابتدا", permissions=["change"])
    def move_first(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        self._move(request, queryset, "first")

    @admin.action(description="صف: یک پله بالاتر", permissions=["change"])
    def move_up(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        self._move(request, queryset, "up")

    @admin.action(description="صف: یک پله پایین‌تر", permissions=["change"])
    def move_down(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        self._move(request, queryset, "down")

    @admin.action(description="صف: انتقال به انتها", permissions=["change"])
    def move_last(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        self._move(request, queryset, "last")

    @admin.display(description="درخواستی")
    def requested_t(self, obj: LoanRequest) -> str:
        return tomans(obj.requested_amount)

    @admin.display(description="تأییدشده")
    def approved_t(self, obj: LoanRequest) -> str:
        return tomans(obj.approved_amount)

    @admin.display(description="تاریخ", ordering="created_at")
    def created(self, obj: LoanRequest) -> str:
        return jdate(obj.created_at)

    @admin.action(description="در حال تماس", permissions=["change"])
    def mark_contacting(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        queryset.filter(status=LoanRequest.Status.NEW).update(status=LoanRequest.Status.CONTACTING)

    @admin.action(description="تأیید معرف", permissions=["change"])
    def approve_referrer(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        for r in queryset:
            run_service(request, services.approve_referrer, r, request.user)

    @admin.action(description="تأیید وام (با مبلغ تأییدشده یا درخواستی)", permissions=["change"])
    def approve(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        for r in queryset:
            if run_service(request, services.approve_loan, r, None, request.user):
                messages.success(request, f"وام {r.person} تأیید شد؛ پس از واریز، تراکنش «پرداخت وام» را ثبت کنید.")

    @admin.action(description="رد درخواست", permissions=["change"])
    def reject(self, request: HttpRequest, queryset: QuerySet[LoanRequest]) -> None:
        queryset.exclude(status__in=[LoanRequest.Status.APPROVED, LoanRequest.Status.DISBURSED]).update(
            status=LoanRequest.Status.REJECTED
        )


# --- dashboard ----------------------------------------------------------------------------------------


@admin.register(MessageTemplate)
class MessageTemplateAdmin(SimpleHistoryAdmin):
    list_display = ("key", "text")
    fields = ("key", "text", "default_text")
    readonly_fields = ("default_text",)

    @admin.display(description="متن پیش‌فرض")
    def default_text(self, obj: MessageTemplate | None) -> str:
        from dastbedast.core.reminders import DEFAULT_TEMPLATES

        if obj is None or not obj.key:
            return format_html_join("", "<p><b>{}</b><br>{}</p>", ((k, v) for k, v in DEFAULT_TEMPLATES.items()))
        return DEFAULT_TEMPLATES.get(obj.key, "—")


@admin.register(Reminder)
class ReminderAdmin(ReadOnlyAdmin):
    list_display = ("created", "template", "person", "channel", "status", "attempts", "error")
    list_filter = ("status", "template", "channel")
    search_fields = ("person__name",)

    @admin.display(description="زمان", ordering="created_at")
    def created(self, obj: Reminder) -> str:
        local = timezone.localtime(obj.created_at)
        return f"{jdate(local.date())} {local:%H:%M}"


def dashboard_view(request: HttpRequest) -> HttpResponse:
    if not request.user.has_perm("fund.view_transaction"):
        raise PermissionDenied
    on = services.today()
    buckets = services.fund_buckets()
    cash = services.cash_on_hand()
    forecast = services.monthly_forecast(on, horizon=settings.FUND_FORECAST_HORIZON, margin=settings.FUND_SAFETY_MARGIN)
    month = JMonth.of(on)
    payouts = services.lender_payouts(month)
    alert, snoozed_until = services.surplus(), services.surplus_snoozed_until(on)
    actions = {sch.Standing.FOLLOW_UP: "پیام یا تماس", sch.Standing.REVIEW: "بررسی دستی"}
    context = {
        **admin.site.each_context(request),
        "title": "وضعیت صندوق",
        "today": jdate(on),
        "buckets": buckets,
        "fmt": {
            name: tomans(getattr(buckets, name))
            for name in ("cash", "equity", "lender_liabilities", "credit", "receivables")
        },
        "ledger_matches": cash == buckets.cash and buckets.balanced,
        "surplus": alert,
        "surplus_snoozed_until": jdate(snoozed_until) if snoozed_until else "",
        "can_snooze": request.user.has_perm("fund.add_surplussnooze"),
        "surplus_available": tomans(alert.available) if alert else "",
        "surplus_rows": [
            {"pk": s.key.pk, "label": str(s.key.person), "amount": tomans(s.balance)}  # type: ignore[attr-defined]
            for s in (alert.fitting if alert else [])
        ],
        "overdue_rows": [
            {
                "pk": r.agreement.pk,
                "person": r.agreement.person,
                "count": len(r.missed),
                "amount": tomans(r.amount),
                "action": actions[r.standing],
            }
            for r in services.overdue(on)
        ],
        "drafts": Transaction.objects.filter(status=Transaction.Status.DRAFT).count(),
        "payout_list": [
            {
                "pk": i.agreement.pk,
                "person": i.agreement.person,
                "amount": tomans(i.amount),
                "iban": mask_iban(i.account.iban) if i.account else "—",
            }
            for i in payouts
        ],
        "payouts_total_fmt": tomans(sum(i.amount for i in payouts)),
        "month": str(month),
        "forecast": forecast,
        "free_to_lend": tomans(forecast.free_to_lend),
        "shortfall": "، ".join(str(m) for m in forecast.shortfall_months),
        "forecast_rows": [
            {
                "month": str(r.month),
                "in": tomans(r.expected_in),
                "out": tomans(r.expected_out),
                "cash": tomans(r.projected_cash),
            }
            for r in forecast.rows
        ],
        "actual_rows": [
            {
                "month": str(r.month),
                "installments": tomans(r.total(K.INSTALLMENT)),
                "deposits": tomans(r.total(K.DEPOSIT)),
                "gifts": tomans(r.total(K.DONATION, K.PLEDGE, K.OWNER_COVER, K.OTHER_IN)),
                "in": tomans(r.money_in),
                "disbursements": tomans(r.total(K.DISBURSEMENT)),
                "payouts": tomans(r.total(K.PAYOUT)),
                "costs": tomans(r.total(K.FEE, K.OTHER_OUT)),
                "out": tomans(r.money_out),
                "net": tomans(r.net),
            }
            for r in services.monthly_actuals(on)
        ],
        "overdue_in": tomans(forecast.overdue_in),
        "at_risk": tomans(forecast.at_risk),
    }
    return render(request, "fund/dashboard.html", context)


def payout_export_view(request: HttpRequest) -> HttpResponse:
    from dastbedast.core.bulk_transfer import EXPORTERS, BulkTransferError, PayoutRow

    if not request.user.has_perm("fund.view_bankaccount"):
        raise PermissionDenied
    month = JMonth.of(services.today())
    rows = []
    for item in services.payout_items(month):
        if item.account is None:
            messages.error(request, f"{item.agreement.person} حساب بانکی فعال ندارد.")
            return HttpResponseRedirect(reverse("fund_dashboard"))
        rows.append(PayoutRow(item.account.iban, item.account.holder_name, item.amount, f"Dast-be-Dast {month}"))
    try:
        body = EXPORTERS[settings.FUND_BULK_TRANSFER_FORMAT](rows)
    except BulkTransferError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("fund_dashboard"))
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="payouts-{month.year}-{month.month:02d}.csv"'
    return response
