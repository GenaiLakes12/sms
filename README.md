# AWS Message Service

A small service that sends **SMS** and **WhatsApp** messages to phone numbers through
AWS End User Messaging. It stores every message in **PostgreSQL**, keeps a log of provider
responses and delivery events in **MongoDB**, and runs in **Docker on an EC2 instance**.

```
your app ── POST /api/v1/messages ──► api (FastAPI) ──► PostgreSQL  (messages table = queue + status)
                                                             │
                                          worker ◄───────────┘  picks up queued messages
                                             │  SendTextMessage / SendWhatsAppMessage
                                             ▼
                               AWS End User Messaging  (SMS, WhatsApp)
                                             │  delivery events
                                             ▼
                                  Amazon SNS topic ── HTTPS ──► api /webhooks/sns ──► status updated
                                                                        └──► MongoDB (event log, WhatsApp replies)
```

| Container | Purpose |
|-----------|---------|
| `api`      | REST API (port 8000), the send page (`/ui/`) and the SNS webhook |
| `worker`   | Sends queued messages, retries temporary failures with backoff |
| `postgres` | Messages and their status |
| `mongo`    | Provider requests/responses, delivery events, inbound WhatsApp messages |
| `migrate`  | Creates/updates the database tables, then exits |
| `caddy`    | HTTPS with an automatic Let's Encrypt certificate (`--profile https`) |

## Quick test without AWS: WhatsApp through Meta's free test number

1. On developers.facebook.com, create an app with the WhatsApp use case and open *WhatsApp → API Setup*.
2. Generate the temporary access token, copy the test number's *Phone number ID*, and add your own
   number under *To* (verify it with the code Meta sends to your WhatsApp).
3. In `.env`: `WHATSAPP_PROVIDER=meta`, `META_ACCESS_TOKEN=…`, `META_PHONE_NUMBER_ID=…`, then
   `docker compose --profile https up -d --force-recreate api worker`.
4. On the send page, tick only WhatsApp and set the template name to `hello_world`. After you reply
   from your phone, plain text works for 24 hours.

The test number is free but reaches only the 5 numbers you add, and the temporary token expires after
about 24 hours.

To see `delivered` / `read` / `failed` on the page and save replies, connect Meta's webhook:
set `META_APP_SECRET` (app dashboard → *App settings → Basic*) and `META_WEBHOOK_VERIFY_TOKEN`
(any random text) in `.env` and restart; then in *WhatsApp → Configuration → Webhook* enter callback URL
`https://ui.fasthire99.com/webhooks/meta` and the same verify token, click *Verify and save*, and
subscribe to the **messages** field.

## 1. AWS setup (one time, region ap-south-1 Mumbai)

### SMS: AWS End User Messaging SMS
1. **India sender ID (TRAI DLT).** Register your business, sender ID and message templates on a
   DLT portal, then register the sender ID in the End User Messaging SMS console. You get an
   **Entity ID**, and a **Template ID** for each template. They go into `SMS_ORIGINATION_IDENTITY`,
   `SMS_INDIA_ENTITY_ID` and `SMS_INDIA_DEFAULT_TEMPLATE_ID` (or send `sms_dlt_template_id` per
   message). The SMS text must match the registered template exactly, or carriers block it.
2. **Sandbox.** New accounts can only send to verified numbers. Verify your own number for testing,
   then request production access in the console.
3. **Spend limit.** The default monthly SMS spend limit is USD 1. Request an increase.
4. **Delivery receipts.** Create a configuration set (for example `messaging`) and add an event
   destination of type Amazon SNS with *All SMS events*. Choosing *New Amazon SNS topic*
   (for example `messaging-events`) creates the topic with the right permissions.

### WhatsApp: AWS End User Messaging Social
1. In the End User Messaging Social console, link your WhatsApp Business Account
   (a Meta Business account and a phone number that is not already registered on WhatsApp).
2. Copy the phone number's ID (`phone-number-id-…`); it goes into `WHATSAPP_PHONE_NUMBER_ID`.
3. Create message templates and wait for Meta's approval. Only message people who agreed to
   receive WhatsApp messages from you.
4. On the WhatsApp Business Account, set the **event destination** to the same SNS topic, and
   add the `social-messaging.amazonaws.com` statement from
   [deploy/sns-topic-policy.json](deploy/sns-topic-policy.json) to the topic's access policy
   (replace `ACCOUNT_ID`).

### IAM role for the EC2 instance
Create an IAM role for EC2 with the policy in [deploy/iam-policy.json](deploy/iam-policy.json).
The containers use this role automatically, so no AWS access keys go into `.env`.

## 2. Deploy on EC2

1. **Launch an instance** in ap-south-1: **Ubuntu 24.04 LTS** (recommended) or Amazon Linux 2023,
   **`t3.medium` (2 vCPU, 4 GB RAM)**, 30 GB gp3 disk, with the IAM role from above.
   Security group: port 22 from your IP only, ports 80 and 443 from anywhere.
   All containers (PostgreSQL, MongoDB, API, worker, Caddy) run on this one instance and use
   about 1.5–2 GB of memory together.
2. **Domain `ui.fasthire99.com`.** Allocate an Elastic IP and attach it to the instance. Your DNS
   is at GoDaddy: in *My Products → DNS* for `fasthire99.com`, add a record of type **A**, name
   **`ui`**, value **the Elastic IP**. HTTPS needs this record, and SNS only delivers to HTTPS
   endpoints with a valid certificate. Check it with `nslookup ui.fasthire99.com` before step 7.
3. **Let containers use the instance role.** EC2 console → the instance → *Actions* →
   *Instance settings* → *Modify instance metadata options* → IMDSv2 *Required*,
   *Metadata response hop limit* **2**. (CLI alternative, e.g. from AWS CloudShell:
   `aws ec2 modify-instance-metadata-options --region ap-south-1 --instance-id i-0123456789abcdef0 --http-tokens required --http-put-response-hop-limit 2 --http-endpoint enabled`.)
4. **Copy the project to the server and install Docker.** From the folder that contains
   `awsmessage service` on your PC (SSH user is `ubuntu` on Ubuntu, `ec2-user` on Amazon Linux):
   ```
   scp -i your-key.pem -r "awsmessage service" ubuntu@<elastic-ip>:~/awsmessage
   ssh -i your-key.pem ubuntu@<elastic-ip>
   cd ~/awsmessage
   bash deploy/install-docker.sh
   exit                                   # log in again so your user can run docker
   ```
5. **Run the tests on the server** (throwaway in-memory databases; your real data is not touched):
   ```
   cd ~/awsmessage
   docker compose -f docker-compose.test.yml run --rm --build tests
   docker compose -f docker-compose.test.yml down
   ```
6. **Configure.** `cp .env.example .env`, then edit `.env` (`nano .env`):
   - `API_KEY`, `POSTGRES_PASSWORD`, `MONGO_PASSWORD`: each from `openssl rand -hex 32`
   - `DOMAIN=ui.fasthire99.com` (already filled in)
   - keep `SMS_PROVIDER=console` and `WHATSAPP_PROVIDER=console` for the first start
7. **First start in safe mode** (messages are only written to the worker log):
   ```
   docker compose --profile https up -d --build
   docker compose ps -a                   # services "healthy", migrate "Exited (0)"
   curl https://ui.fasthire99.com/health/ready
   ```
   Open `https://ui.fasthire99.com/` (the send page, see section 3), send a test message,
   and watch `docker compose logs -f worker`.
8. **Switch to real sending.** In `.env` set `SMS_PROVIDER=aws`, `WHATSAPP_PROVIDER=aws`, the SMS
   values (`SMS_ORIGINATION_IDENTITY`, `SMS_CONFIGURATION_SET`, `SMS_INDIA_ENTITY_ID`,
   `SMS_INDIA_DEFAULT_TEMPLATE_ID`), `WHATSAPP_PHONE_NUMBER_ID`, and
   `SNS_ALLOWED_TOPIC_ARNS=arn:aws:sns:ap-south-1:ACCOUNT_ID:messaging-events`. Then:
   ```
   docker compose --profile https up -d
   ```
   Tip: `SMS_DRY_RUN=true` makes AWS validate each SMS without delivering or charging it.
9. **Connect delivery events.** In the SNS console, create a subscription on `messaging-events`:
   protocol HTTPS, endpoint `https://ui.fasthire99.com/webhooks/sns`, raw message delivery
   **off**. The service confirms the subscription by itself.
10. **Test with your own (verified) number** and check `GET /api/v1/messages/{id}` until it shows
    `delivered`.

## 3. Send page

Open `https://ui.fasthire99.com/` in a browser (it redirects to `/ui/`):

1. Enter the phone number (several numbers: separate them with commas).
2. Tick **SMS**, **WhatsApp**, or both.
3. Type the message.
4. Enter the API key (`API_KEY` from `.env`; the browser keeps it only for that tab) and click **Send**.

The page shows each message's status and refreshes it every few seconds until it is
`delivered`, `read` or `failed`. Under **Templates (optional)** you can set an SMS DLT template ID
and a WhatsApp template name with its values. WhatsApp needs a template unless the person
messaged you in the last 24 hours.

The page itself is public, but nothing can be sent without the API key, so share the key only
with people who may send messages.

## 4. API

All `/api/v1/...` requests need the header `X-API-Key: <API_KEY>`.
Interactive documentation: `https://ui.fasthire99.com/docs`.

**Send SMS and WhatsApp to one or more numbers**

```bash
curl -X POST https://ui.fasthire99.com/api/v1/messages \
  -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"to": ["9876543210"], "channels": ["sms", "whatsapp"], "text": "Your order 1234 has shipped."}'
```

Numbers without `+<country code>` are read as `DEFAULT_COUNTRY` (India by default), so
`9876543210`, `09876543210` and `+91 98765 43210` all become `+919876543210`.
The response (HTTP 202) contains one message per number and channel:

```json
{
  "request_id": "0b6f…",
  "messages": [
    {"id": "5c1e…", "channel": "sms", "to": "+919876543210", "status": "queued", "...": "..."},
    {"id": "9a42…", "channel": "whatsapp", "to": "+919876543210", "status": "queued", "...": "..."}
  ]
}
```

**WhatsApp template.** WhatsApp only accepts free-form text within 24 hours after the customer
last messaged you. Outside that window, send an approved template:

```json
{
  "to": ["9876543210"],
  "channels": ["sms", "whatsapp"],
  "text": "Dear Ravi, your order 1234 has shipped. - MYSHOP",
  "sms_dlt_template_id": "1107000000000000000",
  "whatsapp_template": {"name": "order_update", "language": "en_US", "body_parameters": ["Ravi", "1234"]}
}
```

SMS uses `text`; WhatsApp uses the template when one is given, otherwise `text`.
For templates with headers or buttons, pass Meta's `components` array instead of `body_parameters`.

**Other endpoints**

| Method and path | What it returns |
|-----------------|-----------------|
| `GET /api/v1/messages/{id}` | One message with status, provider ID, error and timestamps |
| `GET /api/v1/messages?to=&status=&channel=&request_id=&limit=&offset=` | Messages, newest first |
| `GET /api/v1/messages/{id}/events` | What was sent to AWS, the response, and each delivery event (MongoDB) |
| `GET /health`, `GET /health/ready` | Liveness; readiness checks PostgreSQL and MongoDB |
| `POST /webhooks/sns` | Called by Amazon SNS, not by you |

**Statuses:** `queued` → `sending` → `sent` → `delivered` → `read` (WhatsApp only), or `failed`
with the reason in `last_error`. Temporary AWS errors such as throttling are retried up to
`WORKER_MAX_ATTEMPTS` times with growing delays.

**No duplicates on retry:** send an `Idempotency-Key: <your unique id>` header. Repeating a request
with the same key returns the original messages (HTTP 200) instead of sending again.

## 5. Operations

```
docker compose logs -f api worker                          # logs (rotated automatically)
docker compose ps                                          # health of each container
docker compose up -d --scale worker=2                      # more sending throughput
docker compose --profile https up -d --build               # after copying a new version
```

Backups (store the files off the instance, for example in S3):

```
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > postgres-$(date +%F).sql.gz
docker compose exec -T mongo sh -c 'mongodump -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --db messaging --archive --gzip' > mongo-$(date +%F).archive.gz
```

Data lives in the Docker volumes `postgres-data` and `mongo-data`.
`docker compose down -v` deletes them, so never add `-v` on the server.

## 6. Configuration and extending

Every setting is described in [.env.example](.env.example).
To add another SMS/WhatsApp vendor (for example Twilio or MSG91), write a class with a `name`
and a `send(OutboundMessage) -> SendResult` method in `app/providers/` and select it in
[app/providers/__init__.py](app/providers/__init__.py).
