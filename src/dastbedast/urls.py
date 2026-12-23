from django.conf import settings
from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from dastbedast.fund.admin import dashboard_view, payout_export_view
from dastbedast.fund.views import deferral_view, payouts_view, surplus_snooze_view

if settings.OTP_REQUIRED:
    from django_otp.admin import OTPAdminSite

    admin.site.__class__ = OTPAdminSite

admin.site.site_header = "دست به دست"
admin.site.site_title = "دست به دست"
admin.site.index_title = "مدیریت صندوق"

urlpatterns = [
    path("admin/fund/dashboard/", admin.site.admin_view(dashboard_view), name="fund_dashboard"),
    path("admin/fund/payouts/", admin.site.admin_view(payouts_view), name="fund_payouts"),
    path("admin/fund/deferral/", admin.site.admin_view(deferral_view), name="fund_deferral"),
    path("admin/fund/surplus-snooze/", admin.site.admin_view(surplus_snooze_view), name="fund_surplus_snooze"),
    path("admin/fund/payouts.csv", admin.site.admin_view(payout_export_view), name="fund_payout_export"),
    path("admin/", admin.site.urls),
    path("", RedirectView.as_view(url="/admin/", permanent=False)),
]
