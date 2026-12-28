# Processing Shopify webhooks reliably

This design receives webhook events such as `orders/create` and `products/update`, and does not lose them when a downstream service is briefly down.

The main idea is to **save first, answer fast, and process later**. The receiver only stores the event. A separate worker does the real work and can retry for hours without Shopify noticing.

![Architecture diagram: Shopify posts to a receiver, which saves events in a Postgres table. A worker claims them, calls downstream services, and retries failures. Dead events wait for a person.](architecture.png)

## What Shopify does

These facts from Shopify's documentation drive the design:

| Shopify's behaviour | What it means here |
| --- | --- |
| It waits [five seconds for a response](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries), and treats anything outside the 200 range as a failure | Do no slow work before answering |
| It retries a failed delivery [8 times over 4 hours](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries), and can then remove the subscription | Our own downstream problems must never show up as webhook failures |
| Retries carry the same [`X-Shopify-Webhook-Id`](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries) | This ID is the key for removing duplicates |
| It [does not guarantee order or delivery](https://shopify.dev/docs/apps/build/webhooks) | Compare timestamps, and check regularly for missed events |

## 1. Receiving and storing events

The receiver is one endpoint, `POST /webhooks/shopify`. It does four things:

1. Compute an HMAC-SHA256 of the **raw** request body with the app's client secret, and compare it in constant time with `X-Shopify-Hmac-Sha256`. If it does not match, answer `401`. The body must not be parsed first, because re-encoded JSON has different bytes.
2. Insert the event into the `webhook_events` table.
3. Commit.
4. Answer `200`.

If the insert fails because the database is down, the receiver answers `500` and Shopify delivers the event again later. It never answers `200` for an event it has not saved.

```sql
CREATE TABLE webhook_events (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    webhook_id      text NOT NULL UNIQUE,             -- X-Shopify-Webhook-Id
    topic           text NOT NULL,                    -- orders/create, products/update
    shop            text NOT NULL,
    payload         jsonb NOT NULL,
    status          text NOT NULL DEFAULT 'pending',  -- pending, processing, done, dead
    attempts        int  NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_error      text,
    received_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON webhook_events (next_attempt_at) WHERE status IN ('pending', 'processing');
```

**Why a Postgres table and not a message queue?** One store or a few stores produce a volume that Postgres handles easily. The table also gives us duplicate removal, a searchable history and simple replay, with no extra service to run. If volume outgrew it, the receiver could publish to SQS or Google Pub/Sub, and the rest of the design would stay the same.

## 2. Processing and retrying

A worker runs continuously. It claims a small batch of due events:

```sql
UPDATE webhook_events
SET status = 'processing', attempts = attempts + 1,
    next_attempt_at = now() + interval '5 minutes'
WHERE id IN (
    SELECT id FROM webhook_events
    WHERE status IN ('pending', 'processing') AND next_attempt_at <= now()
    ORDER BY next_attempt_at
    LIMIT 10
    FOR UPDATE SKIP LOCKED
)
RETURNING *;
```

- `SKIP LOCKED` lets several workers run at once without claiming the same event.
- The five minutes act as a lease. If a worker crashes, its events become due again when the lease ends. Downstream calls have short timeouts, so a healthy worker finishes well within it.
- Attempts are counted when an event is claimed, so an event that crashes the worker every time still reaches the limit.

After running the handler for the topic, the worker records one of three results:

| Result | Example | Action |
| --- | --- | --- |
| Success | | Set `done` |
| Temporary failure | Timeout, `429`, `5xx` | Set `pending` and wait longer each time: 30 s, 1 min, 2 min, up to 1 hour |
| Permanent failure | Unknown data format, `400` | Set `dead` straight away, because a retry cannot help |

A small random amount is added to each wait, so events that failed together do not all return at the same moment. After 10 attempts, about three hours, the event becomes `dead`.

Dead events stay in the table with their last error and trigger an alert. After fixing the cause, a person sets them back to `pending` with `attempts = 0`.

**Example:** the inventory service is down for 20 minutes. Shopify keeps getting `200`. Events wait in the table and are retried. When the service returns, the backlog clears without anyone acting.

## 3. Not processing the same event twice

Duplicates can enter in two places, so there are two defences.

**Shopify sends the event twice.** `webhook_id` is unique and the insert uses `ON CONFLICT DO NOTHING`. The second delivery changes nothing and still gets `200`.

**The worker runs an event twice.** It could crash after calling a downstream service but before saving `done`. No queue can rule this out, so handlers must be safe to repeat:

- Database writes are upserts keyed on the Shopify ID.
- Calls to other services send `webhook_id` as an idempotency key. The order API in this repository supports this through its `Idempotency-Key` header.
- For a service without idempotency keys, such as some email providers, a rare duplicate is still possible.

**Events can also arrive out of order.** An old `products/update` must not overwrite a newer one, so the write checks Shopify's timestamp:

```sql
INSERT INTO products (shopify_id, title, updated_at) VALUES (...)
ON CONFLICT (shopify_id) DO UPDATE
SET title = excluded.title, updated_at = excluded.updated_at
WHERE products.updated_at < excluded.updated_at;
```

## 4. Catching events that never arrived

Every hour, a reconciliation job asks Shopify's Admin API for orders and products updated since its last successful run, with a small overlap. Anything newer than our copy goes into `webhook_events` with an ID built from the record and its `updated_at`. It then follows the normal path.

This covers a receiver outage longer than Shopify's four hours of retries, and a removed subscription.

## 5. Monitoring

| Signal | Alert when | What it usually means |
| --- | --- | --- |
| **Age of the oldest due event** | Over 10 minutes | The worker has stopped or cannot keep up |
| Dead events | Any | A bug or a long outage; a person is needed |
| Failure rate per downstream service | Over 20% for 5 minutes | That service is down |
| Receiver non-`200` responses | Over 1% for 5 minutes | Shopify is retrying, and the subscription is at risk |
| Receiver response time (95th percentile) | Over 2 seconds | Getting close to the five-second limit |
| Failed HMAC checks | A sudden rise | A wrong or rotated secret, or fake requests |
| Time since the last event | Unusually long for that store | The subscription was removed |
| Events found only by reconciliation | More than a few | Webhooks are being lost |

If only one alert could exist, it would be the age of the oldest due event. It rises for almost any processing problem, whatever the cause. The thresholds are starting points to adjust against real traffic.

Every log line carries the `webhook_id`, so one event can be followed from receipt to result.

## Trade-offs

- **Data is slightly delayed.** Processing normally starts within seconds, not inside the request.
- **Postgres is a single point of failure.** While it is down nothing is accepted, but Shopify's retries and the reconciliation job recover the gap.
- **The table grows.** A daily job deletes `done` events after 30 days. Payloads contain customer data, so they should not be kept longer than needed.
