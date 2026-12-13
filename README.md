# Shonarga Odoo app

Odoo 19 backend for the Shonarga milk delivery customer app
([Android app repo](https://github.com/shrazu/shonarga-andoid-app)).

The repo root is an Odoo addons folder, so Odoo.sh picks up the module directly.

## Module: `shonarga_mobile_api`

Depends only on standard apps: Sales (`sale_management`), Inventory deliveries
(`sale_stock`) and Invoicing (`account`). It works on Community and Enterprise.

What it adds:

- **Phone + OTP login** for customers. Each login gets an app token that lasts
  90 days and is renewed for another 90 days whenever the customer uses the app
  (sliding expiry). Odoo keeps only a hash of it. Logging out in the app ends it.
- **"Available in App"** checkbox on products (Sales tab options) and an app sort order.
- **App orders**: every app order is a normal Sales order with delivery date,
  delivery slot (morning/evening) and payment method (cash on delivery / online).
  Cash orders are confirmed at once. Online orders stay quotations with a payment
  link (Odoo's own portal payment page), and Odoo confirms them when paid.
- **Milk subscriptions** (`Sales > Shonarga App > Milk Subscriptions`): daily or
  chosen weekdays, pause (with optional end date), resume, skip a day, cancel.
  A daily scheduled action creates one confirmed Sales order per delivery day,
  so delivery orders, invoices and stock stay standard Odoo.
- **Out for Delivery** button on app orders, so the app can show that status.
- **App Logins** (`Sales > Shonarga App > App Logins`, and an *App Logins* button
  on the customer form) where a sales manager can log a customer out of the app.

### Login flow

1. App sends the phone number: `POST /api/v1/auth/otp/request`.
2. Customer types the code: `POST /api/v1/auth/otp/verify`. The answer has the
   token, `is_new_customer` and `customer.profile_complete`.
3. If `profile_complete` is false (a new customer), the app shows a short profile
   form (name, address, area) and saves it with `POST /api/v1/me`. Returning
   customers go straight to the home screen.

## API (all JSON, base path `/api/v1`)

Send `Authorization: Bearer <token>` on every call marked 🔒.
Errors: `{"error": {"code": "...", "message": "..."}}` with an HTTP status.

| Method | Path | What it does |
|---|---|---|
| POST | `/auth/otp/request` | `{phone}` sends a login code |
| POST | `/auth/otp/verify` | `{phone, code, name?, device_name?}` returns `{token, is_new_customer, customer}` |
| POST 🔒 | `/auth/logout` | ends this login |
| GET | `/config` | company name, currency, slots, payment methods, earliest delivery date, minimum order |
| GET 🔒 | `/me` | customer profile and saved addresses |
| POST/PUT 🔒 | `/me` | update `name, email, street, street2 (area), city, zip` |
| POST 🔒 | `/me/addresses` | add a delivery address `{label, street, street2, city, zip}` |
| DELETE 🔒 | `/me/addresses/<id>` | remove a delivery address |
| GET | `/products` | products marked "Available in App" |
| GET | `/products/<id>/image` | product picture |
| GET 🔒 | `/orders?limit=&offset=` | the customer's app orders |
| POST 🔒 | `/orders` | `{lines:[{product_id, quantity}], delivery_date?, delivery_slot, payment_method: cod\|online, address_id?, note?}` |
| GET 🔒 | `/orders/<id>` | order with lines, status, payment status and payment link |
| POST 🔒 | `/orders/<id>/cancel` | cancel an unpaid order that is not out for delivery |
| GET 🔒 | `/subscriptions` | the customer's subscriptions |
| POST 🔒 | `/subscriptions` | `{lines, frequency: daily\|weekly, weekdays:[mon..sun], delivery_slot, start_date?, address_id?}` |
| POST 🔒 | `/subscriptions/<id>/pause` | `{until?}` |
| POST 🔒 | `/subscriptions/<id>/resume` | |
| POST 🔒 | `/subscriptions/<id>/skip` | `{date}` |
| POST 🔒 | `/subscriptions/<id>/cancel` | |
| GET 🔒 | `/invoices` | posted invoices, amount due, payment links and `total_due` |

Order `status` values: `placed`, `awaiting_payment`, `confirmed`,
`out_for_delivery`, `delivered`, `cancelled`.
`payment_status`: `unpaid`, `partial`, `paid`.

## Settings (Settings > Technical > System Parameters)

| Key | Default | Meaning |
|---|---|---|
| `shonarga_mobile_api.otp_debug` | `False` | `True` returns the login code in the API answer and the server log, for testing without SMS. **Never `True` in production.** |
| `shonarga_mobile_api.sms_gateway_url` | empty | SMS gateway URL with `{phone}` and `{message}` placeholders (HTTP GET). Override `shonarga.otp._send_sms` for gateways that need POST. |
| `shonarga_mobile_api.sms_message` | `Your Shonarga login code is {code}` | SMS text |
| `shonarga_mobile_api.order_cutoff_hour` | `20` | After this hour (company time zone), the earliest delivery is the day after tomorrow |
| `shonarga_mobile_api.min_order_amount` | `0` | Minimum app order total |
| `shonarga_mobile_api.subscription_lead_days` | `1` | Subscription orders are created this many days before delivery |
| `shonarga_mobile_api.otp_validity_minutes`, `otp_length`, `otp_max_attempts`, `otp_max_per_hour`, `token_validity_days` | 5, 6, 5, 5, 90 | Login limits |

## Setup on Odoo.sh

1. Add this repo to the Odoo.sh project (or as a submodule) and install
   **Shonarga Mobile API**.
2. Set the company time zone to Asia/Dhaka (Settings > Users > your company's
   contact) and the currency to BDT.
3. Create the milk products, tick **Available in App**, set prices. Milk is
   usually VAT-exempt in Bangladesh, so check the product's sales tax.
4. For online payment, enable a payment provider (for example the SSLCommerz
   module) and turn on online payment for quotations in Sales settings.
5. For testing the app before an SMS provider is ready, set
   `shonarga_mobile_api.otp_debug` to `True` on a staging branch only.

## Defaults chosen for the plan's open questions

These are starting choices so the code could be written. Change them when you decide.

| Question | Default in the code |
|---|---|
| Home customers or shopkeepers too? | Home customers only. Shopkeeper (B2B) mode is phase 3. |
| Brand on the app | "Shonarga" (from the repo name) |
| Delivery area, slots, who delivers | Morning and evening slots; one area; own staff, using the Out for Delivery button and standard delivery orders |
| How subscribers pay | Cash on delivery per delivery; dues show in the app (`/invoices` total due). Monthly invoicing can be done in Odoo by invoicing the month's orders together. |
| Which gateway first | None set up yet. Online payment uses whatever Odoo payment provider you enable (SSLCommerz planned). No credentials are in this repo. |
| Odoo version | 19.0 |
| SMS provider | Not chosen. Generic HTTP gateway setting, plus debug mode for testing. |
| App language | English first; Bangla later |

Why not Odoo's Enterprise Subscriptions app: it is built for recurring
invoicing, not for one delivery order per day with skip and pause per day. The
small `shonarga.subscription` model creates normal Sales orders instead, and it
also works on Community.

## Tests

```
odoo-bin -d test_db --addons-path=<odoo>/addons,<this repo> \
  -i shonarga_mobile_api --test-tags /shonarga_mobile_api --stop-after-init
```

The tests cover login (new and returning customer, wrong code, bad token,
sliding token expiry, logout and log-out from Odoo),
product list, cash and online orders, dues, order privacy between customers,
cancelling, and the subscription flow (order creation, skip, pause, resume).
