# Traveller Stop

Traveller Stop is a bilingual marketplace for finding and hosting stays in Bangladesh. The Flask app runs through `wsgi:app`.

## Set up the database

Install the dependencies and set `DATABASE_URL` and a persistent `SECRET_KEY` in the server environment.

```sh
python -m pip install -r requirements.txt
flask --app app init-db
```

For an existing installation, run these additive migrations before deploying. They preserve existing users, listings, bookings, and payments.

```sh
flask --app app init-wallet
flask --app app init-discovery
```

On a new database, set `ADMIN_EMAIL` and a strong `ADMIN_PASSWORD` before running `init-db` to create the initial admin account. Existing admins manage bookings, payment reviews, coupons, and wallets at `/admin`.

## Enable online top-ups

Store the active UddoktaPay key as `UDDOKTAPAY_API_KEY` on the server. The default API base is `https://travellerstop.paymently.io/api` and the default callback origin is `https://travellerstop.com`. Override them with `UDDOKTAPAY_API_URL` and `UDDOKTAPAY_SITE_URL` when deploying elsewhere.

The gateway returns guests to `/wallet/top-up/return` and sends wallet notifications to `/wallet/top-up/webhook`. The app checks payment status and amount with UddoktaPay before adding funds. Guests can spend their balance on stays, and admins can credit approved refunds to the guest’s wallet.

## Search and stay details

Search recognizes English and Bangla destinations and common spellings. Exact matches take priority. When no exact or partial match exists, search can suggest listings with a nearby spelling. Guests can filter by dates, capacity, price, amenities, and property type. The selected trip style changes ranking for that search.

Nearby search uses approximate coordinates with permission. Listings without a property location use a known district or city centre when available. Distances are straight-line estimates. Hosts can add a property category, guest capacity, and an approximate property location when editing a listing. Existing listings without capacity information default to one guest until updated.

Guests can compare up to three stays, download a calendar event for a confirmed paid booking, and review a stay after checkout. Only completed paid bookings qualify for reviews.

Run the discovery regression tests with `python -m unittest discover -s tests`.
