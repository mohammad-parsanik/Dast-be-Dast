# Dast-be-Dast — Plan of Record

A back office for an informal, interest-free (قرض‌الحسنه) lending circle: friends (and friends of friends)
put money in, it is lent to people known through a referrer for necessities, and repayments flow back
out to lenders or into new loans. This document is the agreed design; keep it in sync when scope changes.

---

## 1. Principles

- **One fund, two pools.** Lenders and borrowers are never matched to each other. Money goes into one
  fund; obligations are tracked on both sides and the fund is kept solvent.
- **Human confirms every money movement.** The system suggests, parses, and forecasts; an admin confirms
  each recorded transaction and each payout. Nothing moves money on its own.
- **Real bank balance is the source of truth.** The ledger must reconcile to the balance reported by the
  bank on every SMS.
- **Everything is editable, nothing is overwritten.** Schedules are versioned, confirmed records are
  history-tracked.

## 2. Accounting model

| Bucket | Meaning | Grows with | Shrinks with |
|---|---|---|---|
| **Liabilities** | Lender principal we still owe | New lender deposit | Payout to lender, conversion to donation |
| **Receivables** | Borrower principal still owed to us | Loan disbursement | Borrower repayment, write-off |
| **Equity** | Money nobody gets back | Donations, sponsor contributions, lender→donation conversions, owner cover | Write-offs, bank fees |

**Invariant:** `cash = equity + liabilities − receivables`, checked against the bank balance in every
parsed SMS. A mismatch means a missing or wrong transaction.

**Fund health = equity.** Negative equity means lenders' money is at risk.

## 3. Core concepts

Every flow maps onto **Agreement → Schedule → Installments**, with **Transactions** allocated to installments.

### Agreement kinds

| Kind | Direction of schedule | Default schedule | Notes |
|---|---|---|---|
| `loan` (borrower) | we receive | 6 equal, first due end of month *disbursement+1* | Custom schedules negotiated by phone |
| `deposit` (lender) | we pay | 6 equal, first due end of month *deposit+2* | May be `subordinated` (see §4.3) |
| `donation` | — | none | One-off |
| `pledge` (monthly sponsor) | we receive | monthly, open-ended or N months | Counted as donation (equity). If a sponsor later wants it back, each contribution becomes a `deposit` with a single-installment schedule |

### Schedule templates

- `equal(n, start_offset_months)`: the two defaults above
- `balloon(skip_months)`: nothing for N months, then the whole amount (e.g. "nothing for 3 months, then all")
- `single(date)`: one payment at a fixed, possibly far-off, date (used for subordinated lenders who agree on a date)
- `custom`: free list of `(due_date, amount)`, typed one row per line (Jalali date, tomans). Unlike the other
  templates it keeps the exact day typed, so one row is also a `single(date)` on an exact day.
  Past dates are refused, except the date of an installment that is still unpaid (an overdue one may stay as it is)
- `subordinated`: no dates; paid when the surplus rule fires (§4.3)

### Dates and amounts

- **Calendar:** Jalali. **Due date = last day of the Jalali month**, regardless of disbursement day.
- **Offset counts from the month *after* the disbursement or deposit month.** Example: a loan disbursed on
  1405/07/10 has its first installment due on 1405/08/30. A deposit made on 1405/07/10 has its first
  payout due on 1405/09/30. *(Configurable per agreement.)*
- **Money is stored as integer rials.** The UI shows tomans. Installments are rounded to 100,000 tomans,
  with the remainder on the last one.

### Schedule versions

Renegotiating a schedule (borrower asks for more time, lender gets deferred) creates a **new schedule
version** that replaces only the *unpaid* installments. Earlier versions stay for history, together with
the reason and the admin who made the change.

### Allocation

- A transaction is allocated to one or more **agreements** (`Allocation(transaction, agreement, amount)`).
  Installment status is derived: an agreement's allocated total covers its active installments in due-date
  order, so an installment is *paid*, *partly paid* or *unpaid*. Renegotiation therefore never has to move
  allocations: the new version keeps the covered part of the schedule and re-plans only the rest.
- This handles partial payments, several installments paid at once, and overpayments.
- **A borrower with several loans:** incoming money is applied to the person's **oldest unpaid
  installment across all their loans** (FIFO). An admin can override the allocation.
- Overpayment beyond everything due is held as credit on the person, not silently turned into a donation.

## 4. Policies (decided)

### 4.1 Liquidity shortfall
The forecast (§6) flags any month where projected cash is below obligations. The **deferral tool** shows
that month's lender payouts. The admin picks a few lenders to push to a later month and sees the updated
projection immediately. Only the selected lenders need to be contacted, and each deferral is a schedule
version with its reason.

- Lenders are told when they join that the fund carries risk. The onboarding message states this. It is the
  editable `lender_welcome` template, queued once per lender on the first scheduler pass where they both have an
  active (confirmed) deposit and are linked to the bot, in whichever order that happened. It respects the mute switch.
- If the owner personally covers a loss, it is recorded as an `owner_cover` transaction, which counts as equity.

### 4.2 Sponsors (monthly contributors)
Their contributions are donations (equity). Pledges are tracked as expected against received, and they
get reminders like borrowers do. They can be converted to repayable per §3.

### 4.3 Subordinated ("pay me last") lenders
They have no dates. A **surplus alert** fires only when the fund can repay them **from the cash it holds today**. Money
borrowers still owe does not count: it will eventually cover every lender, so it says nothing about
whether we can pay now.

```
available = cash − approved-but-not-yet-disbursed loans − all remaining regular (non-subordinated) lender payouts
alert when available ≥ the balance of the first subordinated lender in line
```

- Subordinated lenders are considered in the order they deposited (same day: by time, then by record number). The alert lists every lender, in that
  order, whose balance fits in `available` cumulatively; it stops at the first one who does not fit.
- The admin then chooses one of:
  - (a) repay them (a schedule is generated),
  - (b) keep lending and snooze the alert until a date they pick. The snooze covers the whole alert, on the
    dashboard and in the digest; the dashboard shows that it is snoozed and can end it early,
  - (c) convert them to a `single(date)` schedule at an agreed far-off date: «یکجا در یک ماه مشخص» on the
    agreement's schedule page (due at the end of that month, per §3), or a one-row custom schedule for an exact day.

### 4.4 Overdue and default
| State | Trigger | System action |
|---|---|---|
| due | installment date reached | reminder to borrower |
| **follow-up** | 1 missed installment | admin task: message or call |
| **review** | ≥ 2 missed installments | flagged on the dashboard; loan excluded from "collectible" in forecasts |
| **written off** | manual admin decision with a reason | remaining principal moves from receivables to a loss against equity |

### 4.5 Referrers
The referrer is used only to decide who gets a loan. The borrower types the referrer's name as free text.
An admin links it to a known person and **approves the referrer** before the loan can be approved.
The referrer takes on no obligation afterwards and receives no messages about repayment.

### 4.6 Lender → donation
A lender can forgive part or all of what is left. This is recorded as a conversion: the amount moves from
liabilities to equity, and the remaining schedule is adjusted.

### 4.7 Roles (≈3 users)
| Role | Can | Cannot |
|---|---|---|
| **superuser** (owner) | everything | — |
| **operator** | everything in day-to-day work: add people and requests, record **and confirm** transactions, approve referrers and loans, disburse, pay out, renegotiate and defer schedules, write off, convert to donation, reverse a confirmed transaction, send reminders, view reports | the operations that can break the data or the ledger logic: **delete** any record, change **fund accounts** (including opening balances), manage **users and roles**, and edit the **core terms of an active agreement** (person, kind, principal, subordinated flag) |

- Nobody, superuser included, edits a confirmed transaction in place: a mistake is fixed by a reversal
  record plus a new, correct transaction. Schedule versions are likewise never edited, only replaced.
- Every change is kept in an audit history (who, when, before and after).

## 5. Flows

### 5.1 Borrower application (Bale bot)
The bot collects:
1. Full name
2. Phone number, sent through Bale's `request_contact` button, so it is verified by Bale rather than typed
3. Referrer: free text, plus how the borrower knows them
4. Requested amount (the admin may approve a different amount)
5. Purpose: a category (medical, rent, education, living costs, other) plus a short description
6. IBAN (شبا), with an `IR` + 24-digit checksum check, and the **account holder's name** (it may not be the
   applicant's own account)
7. Repayment choice: "6 monthly installments" (default) or "please contact me to agree on terms"
8. Optional notes

After submitting, the application moves through these statuses: `new → contacting → referrer approved →
approved (final amount + schedule) → disbursed`, or it can end as `rejected` / `withdrawn`.

- The approval queue (`new`, `contacting`, `referrer approved`) is ordered manually, in the admin list or with
  the buttons under each request in the bot. There is no automatic priority: new requests join at the end.
- The applicant gets a bot message at each status change.
- When the loan is disbursed, the admin records the outgoing transaction and the schedule starts.
- A second loan is allowed while an earlier one is still open, with FIFO allocation (§3).

### 5.2 Recording incoming money
There are three entry points, each available both in the admin web panel and in the admin section of the bot.

- **«دریافت قسط» (installment received).** Paste the bank SMS; the parser fills in amount, date, balance
  and account. The system **suggests matching people** from due or overdue installments with that amount;
  the admin picks one, and the money is allocated per §3.
- **«وام / اهدای جدید» (new deposit / donation / pledge payment).** Paste the SMS. Then pick an existing
  person or create one (name, phone, IBAN), and pick the kind: `deposit` (choose a schedule template),
  `donation`, or `pledge` payment.
- **«پرداخت انجام شد» (outgoing).** Paste the debit SMS or tick rows of the monthly payout list. This covers
  loan disbursements and payouts to lenders.

Common to all three:
- Every recorded transaction starts as a **draft**. It counts once an admin **confirms** it (any admin may
  confirm, including their own draft, and can record-and-confirm in one step).
- Duplicate protection: a hash of bank, amount, timestamp and balance.

### 5.3 Bank SMS parser
Formats seen so far (samples in [`docs/bank-sms-samples.md`](docs/bank-sms-samples.md)):

| Bank | Sign | Date | Notes |
|---|---|---|---|
| Pasargad | `+20,000,000` | `07/04_17:41` (MM/DD, no year) | account `201.8000.…` |
| Melli | `پايا:116,000,000+` | `0701-19:18` (MMDD, no year) | channel (پایا) in text |
| Resalat | `+45,670,068` | `07/14_09:18` | |
| Mehr Iran | none — label `پرداخت گروهی` | `1405/6/23-10:07` (full) | direction inferred from label, or asked |

- The parser extracts: bank, direction, amount (in rials), resulting balance, timestamp (the year is taken
  from the current date when missing), masked account, and channel.
- Persian and Arabic digits and letters (ي/ی, ك/ک) are normalised before parsing.
- If any field is uncertain, the parser asks the admin instead of guessing.
- The **balance in each SMS is compared against the ledger** (§2).
- Each bank's parser is a small function with its own fixture tests. New banks are added as their SMS format appears.

### 5.4 Monthly report and forecast
For each Jalali month, from the current month through the next 12:

- **Expected in:** borrower installments plus sponsor pledges
- **Expected out:** lender payouts plus approved loans not yet disbursed
- **Actual in and out**, and overdue amounts (per person, and how many months overdue)
- **Projected cash** at the end of each month
- **Free to lend now:** the lowest projected cash over the forecast horizon, minus a safety margin set by
  the admin. Lending more than this creates a shortfall somewhere in the horizon.
- Alerts: shortfall (§4.1), surplus (§4.3), follow-up and review (§4.4), and a ledger/bank mismatch (§2)
- **Payout list** for the month: who, how much, which IBAN. It can be exported as a bulk-transfer file (§7).

### 5.5 Reminders
| Who | When | Channel |
|---|---|---|
| Borrower | 3 days before due; on the due date; +3 days → operator follow-up task | Bale bot (they started it when applying) |
| Sponsor | at the start of each month | the bot (Safir later) |
| Lender | once, the onboarding message (§4.1); when a payout is sent, and when a payout is deferred (only if an admin chooses to notify) | the bot (Safir later) |
| Admins | daily digest: due today, overdue, drafts to confirm, alerts | admin Bale chat |

- Message templates are editable (`MessageTemplate`; the defaults live in `core/reminders.py`).
- Reminders are logged so nobody is messaged twice: each has a unique key in the `Reminder` outbox.
- There is a mute switch per person, for cases handled by phone. It does not silence the operators'
  follow-up task.
- Timing uses windows, so a day without the scheduler loses nothing: borrower from 3 days before the due
  date, again from the due date, operators' follow-up from 3 days after; sponsors in the first 5 days of
  the month, for what they have not yet paid.
- Apart from the onboarding message, lender messages are queued only when an admin ticks the box (payout list, deferral tool) or uses the
  «پیام واریز شد» action on a payout.
- Delivery: the bot if the person started it, otherwise (or if the bot send fails) Safir by phone; with
  neither, the reminder is logged as having no channel. Nothing is sent outside the configured hours.
- A failed send is retried up to four more times within a day, after waits of 10 minutes, 1, 3 and 6 hours, so a
  short outage loses nothing. After a day it is stale and stays failed. The lender onboarding message never goes
  stale: it is then tried once a day until it is sent.
- **For now people are assumed to use the bot** (owner's decision, 2026-12-23). Safir is for later: its code stays
  and is simply left unconfigured.
- **Linking people to the bot.** `/start` offers non-admins two choices: apply for a loan, or register their
  number to receive messages. Registration accepts only the sender's own contact, shared with Bale's button:

  | The number belongs to | Result |
  |---|---|
  | a person with no Bale id, and this Bale id is free | linked |
  | a person already linked to this Bale id | told so |
  | a person linked to another Bale id, or this Bale id belongs to someone else | nothing changes; neutral reply, and the admins get a task (at most one a day per person and Bale id) |
  | nobody | nobody is created; told to contact the fund's admin |

  A loan application follows the same rule, checked when the number is shared and again on submit: if the number
  and the Bale account point at different people (including an account whose owner is on file with another
  number), nothing is created, the reply is neutral and the admins get the task.

  Replies never name anyone or show financial data. An admin can still type the Bale id on the person's page,
  which is also how a bot admin who is a lender gets linked, since their `/start` opens the admin menu.
- **Reminders skipped before the link** are released on the next scheduler pass if the rule that made them would
  still queue them today, with today's amount. Scheduled reminders keep their usual window (and are dropped if
  paid). "Payout sent" and "deferred" messages are released for 7 days, unless the payout was reversed or the
  schedule was changed again. Anything else is stale and stays skipped.

## 6. Architecture

- **Django 5 + PostgreSQL** (SQLite for local development).
  - The Django admin provides the back-office screens, auth, and permission groups.
  - Jalali dates via `jdatetime` / `django-jalali`.
  - Audit history via `django-simple-history`.
  - Custom views on top of the admin: dashboard and forecast, SMS paste forms, approval queue, deferral tool.
- **Domain core as pure Python** (`src/dastbedast/core/`): schedule generation, allocation, forecast,
  alerts, SMS parsers. Fully unit-tested, with no Django imports.
- **Bale bot (Bale's own bot API, not a Telegram library)**, written directly against
  [docs.bale.ai](https://docs.bale.ai):
  - A thin HTTP client over `https://tapi.bale.ai/bot<token>/METHOD`. It follows the client pattern from the
    owner's `Bale-Message-Sender` project (throttle, retry, no retries on 4xx).
  - It receives updates by long polling with `getUpdates`. This needs no public HTTPS endpoint; Bale
    webhooks only accept ports 443 and 88.
  - It runs as a Django management command (`manage.py run_bot`).
  - It uses `request_contact` for phone verification, inline keyboards for menus, and callback data of 64
    bytes or less.
  - Admin chats are whitelisted by Bale user id: each bot admin is linked to a back-office user
    (`bot.BotAdmin`, superuser-managed), so every bot action is attributed and permission-checked like
    the web panel. `/whoami` shows a user their Bale id.
  - Applicants are told about every status change, whichever path made it: `LoanRequest.notified_status`
    records the last status sent, and the bot loop sends the difference.
- **Safir** (the Bale bulk-messaging API, as used in `Bale-Message-Sender`) can send reminders by phone number
  to people who never started the bot. Deferred (§5.5): built but left unconfigured.
- **Scheduler:** `manage.py run_scheduler`, a small loop container: queues due reminders and the daily
  digest, then delivers the outbox. `manage.py send_reminders` runs a single pass (for cron).
- **Deploy:** Docker Compose (app, bot, scheduler, postgres), hosted inside Iran so the Bale APIs are
  reliably reachable (e.g. ArvanCloud, as with previous projects).
- **Security:**
  - IBANs and phone numbers are PII. The public repo holds **no real data**, and fixtures are anonymised.
  - Secrets live in `.env`.
  - Admin logins require 2FA (`django-otp`); backups are encrypted.
  - Personal data is never logged.

### Data model (first cut)
```
Person(name, phone, bale_user_id, referred_by→Person?, referrer_text, referrer_approved, muted, notes)
BankAccount(person, iban, holder_name)
FundAccount(bank, account_hint, label)                 # our accounts; opening balance = an `opening` transaction
Agreement(person, kind, principal, status, subordinated, opened_on, notes)
ScheduleVersion(agreement, version, reason, created_by, active)
Installment(schedule_version, seq, due_date, amount, direction)   # status derived from allocations
Transaction(fund_account, direction, amount, occurred_at, balance_after, raw_sms,
            kind[opening|deposit|donation|pledge|owner_cover|installment|other_in|
                 disbursement|payout|fee|other_out],
            person?, agreement?, status[draft|confirmed], dedupe_hash, reverses?)
Allocation(transaction, agreement, amount)
Adjustment(kind[write_off|to_donation], agreement, amount, reason, by)
LoanRequest(person, requested_amount, purpose, description, repayment_choice, status,
            approved_amount, agreement?, queue_position?)
SurplusSnooze(until, created_by)                       # append-only; the latest row is in force
Reminder(key (unique), person?, agreement?, template, text, channel, status, attempts, error,
         next_attempt_at, sent_at)
MessageTemplate(key, text)                             # overrides a default reminder wording
```

## 7. Automating money movement — findings

| Stage | What | Verdict |
|---|---|---|
| **A. Assisted manual payouts** | The system generates the month's payout list and a **bank bulk-transfer file** (پرداخت گروهی / دستور پرداخت گروهی پایا). The admin uploads it to internet banking and approves it there. | **Build now.** The Mehr Iran SMS shows the account already supports «پرداخت گروهی». Melli offers «دستور پرداخت گروهی پایا», and Pasargad offers Excel bulk transfers. We need the exact file template of the bank used for payouts. |
| **B. Automatic incoming payments** | A reminder carries a Bale **wallet invoice** (`sendInvoice`). The payment lands in the bot's wallet and a `successful_payment` update confirms the installment with no SMS pasting. `inquireTransaction` re-checks status. | **Promising; verify first.** Bale removed card-to-card invoices, so wallet payments are now the only official method. To confirm with Bale support: can a *personal* wallet receive them; what are the per-transaction and daily limits (installments are often 10–20M tomans); what are the fees; how fast are withdrawals to the fund's bank account. |
| **C. Automatic payouts via API** | Payout APIs: Jibit (transfer/settlement), Vandar (Paya payout, up to 1,000 rows per file), Zibal, Finnotech, Podium (group Paya/Satna). | **Not feasible for now.** These are built for registered businesses: merchant onboarding, KYC or a contract, and payouts funded from a provider wallet rather than the fund's own bank account. Registering an informal lending circle as a business adds regulatory exposure. Revisit only if the fund formalises. Regardless of the stage, a human keeps the final approval of every payout. |

Opening accounts at a new bank is therefore **not needed** for automation. Pick the payout bank based on
which one has the most convenient bulk-transfer upload.

## 8. Build phases

Status: ✅ done · 🟡 partly done · ⬜ not started

1. ✅ **Scaffold:** Django project, settings, Docker Compose, ruff/mypy/pytest, CI.
2. ✅ **Domain core:** Jalali month math, schedule templates, allocation (partial, over-, multi-loan FIFO),
   schedule versioning, ledger buckets, and the invariant. Property tests for rounding and allocation.
3. ✅ **Models, admin and roles:** superuser/operator groups, history, 2FA. No import: the fund starts fresh
   (last year's accounts are closed); each fund account gets an opening balance recorded as equity.
4. ✅ **SMS parsers and the transaction entry flows** in the web panel (§5.2, §5.3), including the payout
   tick-list (web panel and bot).
5. ✅ **Forecast and dashboard:** monthly report with actual in/out, free-to-lend, and the shortfall, surplus,
   and overdue alerts, plus the deferral tool with a before/after preview.
6. ✅ **Bale bot:** borrower application, status updates, and admin flows (the three buttons, approval
   actions, daily digest). `manage.py send_digest` sends the digest by hand; the scheduler sends it daily.
7. 🟡 **Reminders:** bot plus Safir, templates, logging, scheduler. Built; the Safir client follows the
   `Bale-Message-Sender` pattern but has not been run against the live API (deferred, §9).
   - ✅ **7b. Bot linking and leftovers:** registering a number in the bot and releasing reminders skipped before
     the link (§5.5), the lender onboarding message (§4.1), snoozing the surplus alert and far-off dates for
     subordinated lenders (§4.3), custom schedules (§3), manual ordering of the approval queue (§5.1).
8. 🟡 **Bulk-transfer export** in the payout bank's format (Stage A).
9. ⬜ **Bale wallet invoices** (Stage B), once §7 is verified.

Still missing from the partly-done phases: a live test of Safir sending (7; deferred by the owner), and the
payout bank's real file format (8; a placeholder CSV is exported until then, listing lender payouts and
approved loans waiting to be paid).

## 9. Still open

- [x] Records to import: **none**. Last year's accounts are closed; the fund starts fresh.
- [ ] Which bank is used for payouts, plus a sample (blank) bulk-transfer template. *Until then the export
      writes a generic placeholder CSV (`core/bulk_transfer.py`) that will be swapped for the bank's format.*
- [x] Month-offset example in §3 confirmed (disbursed 1405/07/10 → first installment 1405/08/30).
- [x] Bale bot token: received (@dastbedastbot), kept in `.env` only.
- [ ] Safir access, for Phase 7. **Deferred by the owner on 2026-12-23:** for now people are assumed to use the bot.
- [ ] Hosting: probably ArvanCloud, not final.
- [ ] Bale wallet questions from §7-B, sent to Bale support.
