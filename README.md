# Dast-be-Dast (دست به دست)

Back office for an interest-free (قرض‌الحسنه) lending circle among friends: lenders, donors and monthly
sponsors fund a single pool; people known through a referrer borrow from it for necessities and repay in
installments. The system tracks agreements and schedules on both sides, parses bank SMS notifications to
record money in and out, forecasts monthly cash, and reminds people through a [Bale](https://bale.ai) bot.

**Status:** domain core, data model, admin panel, roles, SMS paste, payout list, dashboard, forecast,
deferral tool, the Bale bot (applications, registering a number, status updates, admin entry flows, digest)
and reminders (through the bot, scheduler) are built. Waiting on outside input: the payout bank's
bulk-transfer format and Bale wallet invoices. Sending by phone number (Safir) is built but deferred.
See [PLAN.md](PLAN.md) for the agreed design and §8 for phase status.

Stack: Django 5.2 + PostgreSQL (SQLite locally), Jalali dates, Bale bot API + Safir, Docker Compose.

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export DJANGO_DEBUG=1            # SQLite, no 2FA
python manage.py migrate
python manage.py setup_roles     # creates the "operator" group
python manage.py createsuperuser
python manage.py runserver       # http://localhost:8000/admin/
python manage.py run_bot         # Bale bot, long polling (needs BALE_BOT_TOKEN in the environment)
python manage.py run_scheduler   # reminders + daily digest loop (send_reminders runs a single pass)

pytest && ruff check . && ruff format --check . && mypy
```

## First run in production

1. `cp .env.example .env`, fill it in, then `docker compose up -d --build`.
2. `docker compose exec app python manage.py createsuperuser`, then
   `docker compose exec app python manage.py otp_setup <username>` and scan the QR code (admin login
   needs the 6-digit code).
3. In the admin (as superuser): add each **fund account** (حساب صندوق), then record its opening balance
   as a transaction of kind «مانده اول دوره» and confirm it.
4. Create the other admins as staff users in the **operator** group, and run `otp_setup` for each.
5. Bot: each admin sends `/whoami` to the bot; the superuser adds them under «مدیران در بازو» with that id.
   The `scheduler` service sends the admins' digest every morning along with the reminders.
6. Ask lenders, sponsors and borrowers to open the bot, press `/start` and choose «ثبت شماره برای دریافت
   پیام‌ها»; their phone number must already be on their person page. Leave `SAFIR_API_KEY` and `SAFIR_BOT_ID`
   empty for now (sending by phone number is for later). Reminder wording can be changed under «متن پیام‌ها»; everything sent is under «یادآوری‌ها».

## Day-to-day

- **Money in/out:** Transactions → Add. Paste the bank SMS; amount, time, balance and account are filled in.
  Pick the kind and the person, tick «همین حالا تأیید شود» or confirm drafts later from the list.
  A new lender deposit creates its agreement and 6-payment schedule automatically.
- **Loans:** Loan requests → approve the referrer → approve → after paying the borrower, record a
  «پرداخت وام» transaction for the agreement; the schedule starts from that date. The list is in queue order;
  reorder it with the «صف: …» actions.
- **In the bot (admins):** «دریافت قسط», «وام / اهدای جدید», «پرداخت انجام شد»: paste the bank SMS, pick
  the kind and person, then «ثبت و تأیید» or «فقط پیش‌نویس». «درخواست‌ها» lists the loan queue with
  approve/reject buttons (approve and reject ask twice) and buttons to reorder it; «خلاصه روز» shows the digest.
- **Payout list:** «لیست پرداخت ماه» (admin home, dashboard, or the bot) lists this month's lender payouts
  and approved loans waiting to be paid. Tick what you paid and press «پرداخت انجام شد»; optionally the
  lenders get a "sent" message.
- **Reminders:** borrowers are reminded 3 days before and on the due date; 3 days after, the admins get a
  follow-up message. Sponsors are reminded in the first days of the month. A lender gets one message
  explaining the fund's risk once their deposit is confirmed and they are linked to the bot. «بی‌صدا» on a
  person stops their reminders. People not linked to the bot get nothing: see «بدون راه ارتباطی» under
  «یادآوری‌ها». If someone's number clashes with another Bale account, the admins get a message and fix
  «شناسه بله» on the person page by hand.
- **Mistakes:** confirmed transactions are never edited. Use the «برگشت» action, then record the right one.
- **Schedules:** on an agreement page use «تغییر جدول / تعویق», «سوخت» or «تبدیل به اهدا». «جدول دلخواه» takes one
  installment per line, e.g. `1405/09/30 2,000,000` (tomans), adding up to what is still unpaid.
- **Cash is short:** «ابزار تعویق» shows a month's lender payouts; tick a few, preview the projection
  before and after, then save (each deferral is a schedule version with its reason).
- **Dashboard:** «وضعیت صندوق» on the admin home: ledger check, overdue list, this month's payouts,
  the 12-month forecast, actual money in and out for recent months, and the "pay me last" surplus alert, which can be
  snoozed until a date.

> This repository is public. It must never contain real names, phone numbers, IBANs, bank messages or
> balances — use anonymised fixtures only.
