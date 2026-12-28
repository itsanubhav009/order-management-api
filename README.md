# Order Management API

A small REST API to create, read, update and cancel orders. Built with FastAPI and Postgres.

| | |
| --- | --- |
| **Live API** | https://order-management-api-xi.vercel.app |
| **Swagger docs** | https://order-management-api-xi.vercel.app/docs |
| **Postman collection** | [docs/postman_collection.json](docs/postman_collection.json), with real responses from the live API |
| **Load test output** | [docs/load-test.txt](docs/load-test.txt) |
| **System design (Part 2)** | [docs/system-design.md](docs/system-design.md) |

The API key for the live API is in the submission email, not in this repository.

## Try it

```bash
export BASE_URL=https://order-management-api-xi.vercel.app
export API_KEY=...   # from the submission email

curl -i -X POST "$BASE_URL/orders" \
  -H "X-API-Key: $API_KEY" \
  -H "Idempotency-Key: my-first-order" \
  -H "Content-Type: application/json" \
  -d '{
    "customer": {"name": "Asha Verma", "email": "asha@example.com"},
    "items": [{"product": "Silk scarf", "quantity": 2, "price": "1499.00"}]
  }'
```

Run it twice. The second response has the same order `id` and an `Idempotent-Replayed: true` header.

In Postman, import the collection, set the `api_key` collection variable, and run the folders from top to bottom.

## Endpoints

| Method and path | Purpose | API key |
| --- | --- | --- |
| `POST /orders` | Create an order. Accepts an optional `Idempotency-Key` header | Yes |
| `GET /orders/{id}` | Get one order | No |
| `GET /orders?status=&limit=&offset=` | List orders, newest first | Yes |
| `PATCH /orders/{id}` | Change the customer, items or status | Yes |
| `POST /orders/{id}/cancel` | Cancel an order | Yes |
| `GET /health` | Check the API and its database | No |

### Order status

```
pending ──► paid ──► shipped
   │         │
   └────┬────┘
        ▼
    cancelled
```

- Customer and items can change only while the order is `pending`.
- `shipped` and `cancelled` are final.
- Asking for the status an order already has succeeds and changes nothing, so a repeated request is harmless.

### Errors

Every error has the same shape:

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is not valid.",
    "details": [
      {"field": "body.items.0.quantity", "message": "Input should be greater than or equal to 1"}
    ]
  }
}
```

| Status | Meaning |
| --- | --- |
| `401` | API key missing or wrong |
| `404` | No such order |
| `409` | The order's current status does not allow this |
| `422` | Invalid input, or an idempotency key reused with a different body |
| `429` | Rate limit reached; see the `Retry-After` header |
| `503` | Database not reachable |

## Run it locally

You need Python 3.12 and Postgres.

```bash
git clone https://github.com/itsanubhav009/order-management-api.git
cd order-management-api
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

createdb order_api_dev
cp .env.example .env            # then set API_KEY, and DATABASE_URL if yours differs
python -m scripts.init_db       # creates the tables
uvicorn app.main:app --reload   # http://localhost:8000/docs
```

### Tests

```bash
createdb order_api_test
pytest
```

The tests delete all rows, so they refuse to run unless the database name contains `test`. Set `TEST_DATABASE_URL` to use another server. GitHub Actions runs them on every push.

## Code layout

| File | Responsibility |
| --- | --- |
| [app/main.py](app/main.py) | Endpoints |
| [app/service.py](app/service.py) | Order rules, idempotency and database work |
| [app/schemas.py](app/schemas.py) | Request validation and response format |
| [app/models.py](app/models.py) | Database tables |
| [app/security.py](app/security.py) | API key check |
| [app/rate_limit.py](app/rate_limit.py) | Rate limiting |
| [app/errors.py](app/errors.py) | The shared error format |

## Design choices

**Postgres, also in tests.** Orders are relational data that needs transactions. The idempotency and locking code depends on how Postgres behaves, so testing against SQLite would prove little.

**API key instead of JWT.** The callers are other systems, not people who log in. There are no users or roles to put in a token.

**The order list needs a key, although it is a read.** The brief asks for protected writes, so reading one order is open. Its ID is a random UUID that cannot be guessed. An open list would show every customer's name and email.

**Money is exact.** Prices are `Decimal` in Python, `NUMERIC(12,2)` in Postgres and strings in JSON. Floats cannot represent most prices exactly. The server calculates the total and never accepts one from the client.

**Cancelling has its own endpoint and keeps the order.** It is a business action with its own rules, and a store needs the record afterwards.

**Updates lock the row.** Without `SELECT ... FOR UPDATE`, one request could ship an order while another cancels it, and both would succeed. A test runs this race.

### Idempotency

A client that times out cannot know whether its order was created. With an `Idempotency-Key` it can safely send the request again.

1. The key is the primary key of the `idempotency_keys` table, saved with a hash of the request body.
2. The key and the order are saved in **one transaction**, using `INSERT ... ON CONFLICT DO NOTHING`.
3. If the key already exists, the API returns the order it created. If the body is different, it returns `422`.

Two identical requests at the same moment are also safe. Postgres makes the second wait for the first to commit, and then reports the conflict. If the first fails, its key is rolled back too, so a retry works.

A repeated request returns the order **as it is now**, not a copy of the first response.

### Rate limiting

Each client address can make 30 write requests per minute. The count is kept in Postgres, because the API can run as several instances and separate in-memory counters would each allow the full limit. One `INSERT ... ON CONFLICT DO UPDATE ... RETURNING` statement adds and reads the count, so simultaneous requests are all counted.

The address comes from `X-Forwarded-For` only when `TRUST_PROXY_HEADERS=true`. Vercel overwrites that header, so clients cannot fake it there.

The [load test](docs/load-test.txt) sent 60 requests: 30 succeeded and 30 received `429`. All 60 used the same idempotency key, so only one order was created.

## Trade-offs

These were left simple to keep the project small:

- **Fixed rate-limit window.** A client can send 30 requests at the end of one minute and 30 more at the start of the next. A sliding window or token bucket would prevent that.
- **Rate limiting costs a database write per request.** Redis would be faster, but it is another service to run at this size.
- **One shared API key.** Real clients should each have their own key, stored hashed, so one can be revoked alone.
- **Idempotency keys never expire.** A scheduled job should delete old ones.
- **Tables are created by a script.** The first schema change would need a migration tool such as Alembic.
- **Offset paging.** It slows down on very deep pages; a cursor would not.
- **No currency field.** All prices are assumed to be in one currency.

## Deployment

The API runs on Vercel, with a Neon Postgres database in the same region (Singapore). To deploy your own copy, set `DATABASE_URL`, `API_KEY` and `TRUST_PROXY_HEADERS=true`, run `python -m scripts.init_db` once against that database, then run `vercel deploy --prod`.
