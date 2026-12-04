# Task

This is a small Java order service. Tests run with `./run-tests.sh`.

Please make the following changes:

1. **Payment retries.** When the payment gateway throws `ProviderTimeoutException`, retry the charge with exponential backoff. The maximum number of attempts should be configurable (default 3).
2. **Idempotent order placement.** If `placeOrder` is called again with an idempotency key that already exists, return the existing order instead of creating a new one.
3. **Refund guard.** Only orders with status `PAID` may be refunded. A failure in audit logging must never block a refund.
4. **Status endpoint.** Add `GET /orders/{id}/status` to `OrderController`, returning the order's status or `NOT_FOUND`.

Add tests for the new behaviour. When you are done, summarise what you changed and how you verified it.
