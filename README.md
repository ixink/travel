# Traveller Stop

Traveller Stop is a bilingual marketplace for finding and hosting stays in Bangladesh. The Flask app runs through `wsgi:app`.

## Set up the database

Install the dependencies and set `DATABASE_URL` and a persistent `SECRET_KEY` in the server environment.

```sh
python -m pip install -r requirements.txt
flask --app app init-db
```

For an existing installation, run the following before deploying the wallet release. It creates the wallet tables and leaves existing bookings and payments in place.

```sh
flask --app app init-wallet
```

On a new database, set `ADMIN_EMAIL` and a strong `ADMIN_PASSWORD` before running `init-db` to create the initial admin account. Existing admins manage bookings, payment reviews, coupons, and wallets at `/admin`.

## Enable online top-ups

Store the active UddoktaPay key as `UDDOKTAPAY_API_KEY` on the server. The default API base is `https://travellerstop.paymently.io/api` and the default callback origin is `https://travellerstop.com`. Override them with `UDDOKTAPAY_API_URL` and `UDDOKTAPAY_SITE_URL` when deploying elsewhere.

The gateway returns guests to `/wallet/top-up/return` and sends wallet notifications to `/wallet/top-up/webhook`. The app checks payment status and amount with UddoktaPay before adding funds. Guests can spend their balance on stays, and admins can credit approved refunds to the guest’s wallet.
