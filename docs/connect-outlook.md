# Connect a real Outlook inbox

The demo inbox needs none of this. Follow these steps to have the agent triage mail that
arrives in a real Outlook.com (or Microsoft 365) mailbox. Replies still go out only after you
approve them, but they do go to real people, so approve with care.

## 1. Register an app

You need an Azure account (the free tier is fine).

1. Azure portal → **Microsoft Entra ID** → **App registrations** → **New registration**.
2. **Supported account types**: *Personal Microsoft accounts only* for an Outlook.com/Hotmail
   inbox, or your organization's option for a work mailbox. No redirect URI is needed.
3. **Authentication** → **Advanced settings** → set **Allow public client flows** to **Yes**
   (needed for device-code sign-in).
4. **API permissions** → **Add a permission** → **Microsoft Graph** → **Delegated**:
   `User.Read`, `Mail.ReadWrite`, `Mail.Send`.
5. Copy the **Application (client) ID** into `.env`:

```ini
GRAPH_CLIENT_ID=<application-client-id>
# personal accounts:
GRAPH_AUTHORITY=https://login.microsoftonline.com/consumers
# work accounts: https://login.microsoftonline.com/organizations (or your tenant id)
```

## 2. Let the containers keep the sign-in

Create `docker-compose.override.yml` next to `docker-compose.yml` (Compose loads it
automatically, and `.secrets/` is git-ignored):

```yaml
services:
  api:
    volumes: ["./backend/.secrets:/app/.secrets"]
  worker:
    volumes: ["./backend/.secrets:/app/.secrets"]
```

Then restart: `docker compose up -d --force-recreate api worker`.

## 3. Sign in once

```powershell
docker compose run --rm api python -m app.mail.graph_login
```

Open the link it prints, enter the code and sign in to the mailbox. The token cache is saved
to `backend/.secrets/` and refreshes itself, so there are no tokens to paste into `.env`.

## 4. Give Graph a public URL for the webhook

Graph has to reach `POST /webhooks/graph` on the API (port 8000). For local testing use a tunnel:

```powershell
ngrok http 8000
# or: cloudflared tunnel --url http://localhost:8000
```

## 5. Subscribe the inbox

```powershell
docker compose run --rm api python -m app.mail.graph_subscribe create `
  --tenant acme --mailbox you@outlook.com `
  --notification-url https://<your-tunnel-host>/webhooks/graph
```

Each subscription gets a random `clientState`; only its hash is stored, and notifications that
don't carry it are ignored. Outlook subscriptions expire after about three days. Renew them with:

```powershell
docker compose run --rm api python -m app.mail.graph_subscribe renew
```

(In production, run that on a schedule.)

## 6. Tell it who your vendors are

Senders are verified by their email domain. Mail from a domain that isn't registered to a vendor
gets a reply that discloses nothing. To test from your own address, add a vendor for its domain
and an invoice to ask about:

```powershell
docker compose run --rm api python -m app.admin add-vendor --tenant acme --name "Test Vendor" --domain gmail.com
docker compose run --rm api python -m app.admin add-invoice --tenant acme --vendor "Test Vendor" `
  --number INV-500 --amount 1200.00 --status scheduled --due 2027-01-15 --scheduled 2027-01-10
```

Now send an email such as "When will INV-500 be paid?" to the subscribed inbox. Within a few
seconds it appears in the review queue with a draft.

## How sending works with Graph

On approval the app creates the reply in the mailbox once (`createReply`), stores its id, and
then sends that draft (`/send`). If sending fails, the draft is marked `send_failed`; retrying
sends the same Outlook draft again, and Graph won't send a draft that's already gone out, so a
retry can't produce a second email.
