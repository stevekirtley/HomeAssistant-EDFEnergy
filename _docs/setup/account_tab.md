# Panel Tabs (beta)

The EDF Energy panel is a small dashboard: the page you already know is the **Overview**
tab, and four more sit alongside it.

It is **on by default** from 19.3.0. Turning it off puts the panel back to exactly the
single screen it has always been - no tab bar, nothing moved. If you had turned it off
while it was opt-in, it stays off: the new default only decides for people who never said
either way.

## Turning it on and off

From the panel, which is the quickest way:

1. Open the EDF Energy panel and scroll to the bottom of the **Overview**
2. Flip **Dashboard tabs (beta)**

Or from the settings, if you prefer:

1. Go to **Settings > Devices & services > EDF Energy**
2. Click **Configure** on your account entry
3. Tick or untick **Show the dashboard tabs (beta)** and submit

Both write the same stored setting, so they always agree - there is no separate per-browser
preference to get out of step. The switch is at the foot of the Overview whichever way it
is set, so the way back is always in the same place.

Changing it takes effect immediately and **does not reload the integration**: nothing in the
backend reads this setting, so your entities are not disturbed. Changing any other option
still reloads, as it always did.

!!! note "Administrators only"

    This writes integration configuration, so only an administrator can change it. Everyone
    else sees how it is set and is told why they cannot change it.

## Choosing the tab it opens on

The panel opens on the **Overview** unless you choose otherwise. With the tabs on, pick a
different one under **Open the panel on**, just below the tabs switch at the foot of the
Overview, or in **Configure** alongside **Show the dashboard tabs (beta)**. **Usage** is a
good choice if you mostly open the panel to see what you've used.

- It applies to everybody who opens the panel, and only an administrator can change it,
  the same as the tabs switch.
- It's only offered while the tabs are on. With them off there's one screen and nothing to
  choose. Turning the tabs off keeps your choice for when you turn them back on.
- In **Configure**, the choice appears once the tabs are on, so if you turn the tabs on
  there, open **Configure** again to choose. The panel offers it straight away.
- Like the tabs switch, changing it doesn't reload the integration.

## The tabs

| Tab | What is on it |
|-----|---------------|
| **Overview** | Everything that was on the panel before, unchanged: the car controls, the schemes, and the off-peak and dispatch history |
| **Charging** | Just the car: the smart charge controls, the off-peak windows and the dispatch windows |
| **Usage** | The consumption chart |
| **Predictor** | Whether free electricity looks likely, from the Power Perks Predictor |
| **Perks** | The schemes - World Cup, Flextras free hours, free electricity sessions - and your referrals |
| **Account** | The money: balance, statements, transactions and refunds, the emails EDF have sent you, and your tariffs and meters |

Nothing was taken off the Overview to make room. The Charging and Perks tabs are cuts of
the same cards, so a change in one place shows up in both.

## Predictor

[powerperkspredictor.app](https://powerperkspredictor.app) works out whether EDF are likely
to give away free electricity, from the day-ahead auction and the week's weather. This tab
shows tomorrow's call, the week ahead with the reasoning behind each day, and how the
predictions have actually scored. The site itself is linked at the top of the tab - it is
the full thing, and it works from anywhere.

!!! info "Nothing is fetched until you open this tab"

    There is no coordinator behind this tab and no entity: the feeds are read when the tab
    is opened and cached for a quarter of an hour, so flicking between tabs does not keep
    asking. An install whose owner never opens the tab never contacts the site at all. The
    artwork is loaded from the site by your browser, so opening the tab is a visit.

    Nothing from it is written to an entity, an attribute or the recorder. It is somebody
    else's forecast rather than anything belonging to your account, so there is nothing
    here to automate against - use the free electricity sensors for that.

## Account

### At a glance

Balance, the last statement, the next payment and how much EDF would refund. These four are
also published as sensors - see [Billing sensors](#billing-sensors) below.

### Statements

Every statement on the account, newest first, with the period it covers, what it charged
and the balance it closed on. **Open** fetches the PDF from EDF and opens it in a new tab.

!!! info "Statement links are not stored"

    EDF hand out a short-lived signed link rather than a permanent URL. It is fetched at the
    moment you press **Open** and expires within the hour, so nothing is cached, written to
    an attribute, or kept anywhere in Home Assistant. Pressing **Open** again gets a fresh
    one.

### Transactions

The account ledger - charges, payments, credits and refunds - signed so it reads like a
statement rather than a column of positive numbers. EDF report every amount positive and
leave the direction to the entry's type, so the integration applies the sign.

The running balance after each entry is shown underneath the amount, which makes it
possible to check the ledger adds up.

### Refunds

How much of your credit balance EDF say they would refund, whether they say a refund can
be requested at the moment (and their reason if not), and your past refunds with their
status.

!!! info "Refunds are requested from EDF directly"

    EDF no longer accept refund requests from third-party apps, so the panel can't send
    one. To ask for a refund, phone or email EDF. What the panel shows is what EDF report
    for the account, and a refund you ask them for appears under past refunds once they
    have logged it.

!!! warning "The refundable amount is not your balance"

    EDF only refund what has been paid in by direct debit, which can be a small fraction
    of a credit balance.

EDF's eligibility flag is advice rather than a rule. On one account it read
`HAS_NOT_GIVEN_READINGS_RECENTLY` while EDF went on to accept and pay two requests made
anyway, so it is shown as EDF give it rather than as the last word.

Statuses seen so far run `REQUESTED` → `SUBMITTED` → `PAID`.

### Emails from EDF

Every email EDF have sent to the account, newest first: bills, plan changes, Direct Debit
updates, referral news and so on. The list shows 20 at a time with the subject and when it
was sent, and **Older emails** loads the next 20. Select one to read it as EDF sent it;
select it again, or press **Close**, to put it away. Any attachment, such as the PDF of a
statement, is linked above the email.

!!! note "Administrators only"

    The emails include password resets and replies to support requests, and the panel is
    open to everybody in Home Assistant, so only an administrator can see them. Everybody
    else is told so.

!!! info "Emails are not stored"

    The list is fetched from EDF when you open the Account tab, and a whole email only when
    you select it. Nothing is cached, written to an entity or attribute, or kept in the
    recorder. Attachment links are short-lived, like statement links, so select the email
    again for a fresh one.

Each email is shown in a sandboxed frame: it can't run scripts or submit forms, and its
links open in a new tab. Its images load from EDF's servers, as they would in your mail app.

### Tariffs and meters

Every electricity and gas meter point on the account, with its MPAN or MPRN, meter serial,
make and firmware, and whether EDF consider it smart.

Underneath each meter point is its tariff history: the agreement in force marked **Live**,
and every agreement that has ended beneath it. This comes out of the account information
the integration already holds, so it costs no extra calls to EDF.

!!! note

    EDF's API gives the integration tariff and product *codes*, not the name the tariff is
    marketed under. `EDF_EV_FIX_GOELEC_18M_HH` is the product EDF call "Go Electric 18m".
    The full tariff code is shown underneath, which is the one to match against a bill.

## Perks

### Referrals

Your referral link and reward amounts, how many people have joined on it, and the list of
them with each one's status - EDF's own wording, so "Paid" and "Switch in progress" appear
as they do in the app.

!!! info "Referral names are not stored"

    These are other people's names. They are fetched from EDF while the tab is open and
    rendered, and that is all - there is no sensor, no attribute and no recorder row holding
    them.

The referral total is EDF's own figure, less any that were cancelled. EDF count a sign up that
is still switching in their total, however long it has been stuck, so the total can include
rewards that are never going to be paid. Most are paid within three weeks or so of joining.

If one has been switching for months, an administrator can press **Write off** on it. It moves
out of the pending figure and onto its own "written off, not counted" line, and the total drops
by its reward. **Count it** puts it back. If EDF pay it after all, or cancel it, it counts as
paid or cancelled by itself, so nothing needs undoing. Nothing is sent to EDF. The choice is
saved with the integration's settings, so it survives updates and restarts.

## Usage

One chart covering every meter on the account - electricity import, export and gas together
- in kWh or in pounds, by **Day** (a month at a time), **Month** (a year at a time) or
**Year**.

The cost view uses the
[`_includingsc` statistics](./energy_dashboard.md#previous-day-consumption), so it includes
the standing charge and matches your bill. Export has no standing charge, so it uses the
plain cost statistic.

!!! warning "Today will always look empty"

    The chart is built from the same daily statistics as the energy dashboard, and EDF
    publish readings **one to two days behind**. The current day, and often yesterday, will
    have nothing against them. That is EDF's data arriving late, not a gap in your meter.

    It also means a brand new install has nothing to chart until the first day's statistics
    land. Days from before you installed the integration are filled in on startup, up to a
    fortnight back.

## Billing sensors

Four sensors come with this, and unlike the tabs they are **not** behind the beta flag -
they are created whichever way the flag is set: account balance, last bill amount, next
payment amount and refund status. See [Billing entities](../entities/billing.md) for what
each one carries and how to read it.

## Supporting the work

At the very foot of the Overview is a short card with the ways to support development: Ko-fi
and GitHub Sponsors, and referral links for Fuse Energy, Axle Energy and Monzo. Most of them
credit you as well - Fuse is currently £100 each - and they are only worth anything to people
who were going to sign up anyway.

Fuse have no per-person link, so the card calls out the friend code to use at sign up; the
credit comes from the code rather than from the link.

It is on the Overview only, there is nothing fetched behind it, and none of it is expected -
using the integration and reporting what breaks is support enough.

## Why it is beta

The layout is expected to change between releases. If something looks wrong, please
[raise an issue](https://github.com/stevekirtley/HomeAssistant-EDFEnergy/issues) with a
screenshot rather than assuming it is meant to look that way.
