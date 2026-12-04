# Verified Behavioural Explanation

`vbe 9b6319ace790e76c` · base `5f6079421a73` · head `1c7ea34d519b` · witness-frontend/0.1.0 (javac 26)

> **Needs targeted inspection: 2 unknowns, 0 coverage gaps**

## Unknowns and gaps

- project: compile_error cannot find symbol (src/main/java/com/acme/orders/payment/PaymentService.java:6)
- project: compile_error cannot find symbol (src/main/java/com/acme/orders/payment/PaymentService.java:31)

## Behaviour changes by operation

**GET /orders/{id}/status**

- **C-0023** `OrderService.findOrder(String)` · api_contract · L1 · introduced — New public method OrderService.findOrder(String)
- **C-0024** `OrderService.findOrder(String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findById(..) on every path
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
- **C-0039** `OrderController.status(String)` · api_contract · L1 · introduced — New HTTP endpoint GET /orders/{id}/status handled by OrderController.status(String)
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: not_compilable)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: not_compilable)
- **C-0040** `OrderController.status(String)` · api_contract · L1 · introduced — New public method OrderController.status(String)
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: not_compilable)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: not_compilable)
- ⚠ **C-0041** `OrderController.status(String)` · inputs_outputs · L3 · modified — Test OrderControllerTest#statusOfExistingOrder is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.refund(String)
- ⚠ **C-0042** `OrderController.status(String)` · inputs_outputs · L3 · modified — Test OrderControllerTest#statusOfUnknownOrderIsNotFound is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- **C-0043** `OrderController.status(String)` · control_flow · L1 · introduced — Calls OrderService.findOrder(..) on every path
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: not_compilable)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: not_compilable)

**POST /orders**

- ⚠ **C-0007** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#chargesThroughGateway is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0008** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#defaultsToThreeAttempts is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0009** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#doesNotRetryOtherExceptions is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0010** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0011** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0012** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#rejectsNonPositiveAmount is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0013** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0014** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — Test PaymentServiceTest#singleAttemptMeansNoRetry is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- **C-0015** `PaymentService.charge(ChargeRequest)` · control_flow · L1 · introduced — Calls PaymentService.submitWithRetry(..) on every path except early exits (`request.amountCents() <= 0`)
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#defaultsToThreeAttempts (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: not_compilable)
  - audit: Universal form refuted: counter-witness path leaves the method at src/main/java/com/acme/orders/payment/PaymentService.java:54-56 before reaching the call; statement narrowed
- **C-0017** `PaymentService.submitWithRetry(ChargeRequest)` · control_flow · L1 · introduced — Pauses execution via Sleeper.sleep(..) only inside catch (ProviderTimeoutException)
  - assumes: Dispatches through interface Sleeper; the implementation wired at runtime (DI) was not analysed
- ⚠ **C-0025** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#differentIdempotencyKeysCreateSeparateOrders is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0026** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0027** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#placedOrderIsPaid is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0028** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging is not_compilable on head (base: fail)
  - limitation: Observed only for the inputs in this test
- **C-0029** `OrderService.placeOrder(String, long, String, String)` · control_flow · L1 · introduced — New early exit: if `existing.isPresent()` (inside if (idempotencyKey != null)) -> return existing.get(); skips OrderRepository.save(..), Order.setStatus(..) on that path
  - observed in: OrderServiceTest#differentIdempotencyKeysCreateSeparateOrders (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#placedOrderIsPaid (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: not_compilable)
- **C-0030** `OrderService.placeOrder(String, long, String, String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findByIdempotencyKey(..) only inside if (idempotencyKey != null)
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
  - observed in: OrderServiceTest#differentIdempotencyKeysCreateSeparateOrders (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#placedOrderIsPaid (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: not_compilable)

**internal (no HTTP entry point reaches it)**

- **C-0001** `PaymentService(PaymentGateway, AuditLogger)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0002** `PaymentService(PaymentGateway, AuditLogger, int, long)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long) (dependency wiring for bean PaymentService)
- **C-0003** `PaymentService(PaymentGateway, AuditLogger, int, long)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0004** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper) (dependency wiring for bean PaymentService)
- ⚠ **C-0031** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#refundMarksOrderRefunded is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- ⚠ **C-0032** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#refundOfUnknownOrderFails is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0033** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#refundRejectedWhenAlreadyRefunded is not_compilable on head (base: fail)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- ⚠ **C-0034** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#refundRejectedWhenOrderNotPaid is not_compilable on head (base: fail)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0035** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails is not_compilable on head (base: fail)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- ⚠ **C-0036** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Test OrderServiceTest#successfulRefundIsAudited is not_compilable on head (base: pass)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- ⚠ **C-0044** `OrderControllerTest` · inputs_outputs · L3 · modified — Test OrderControllerTest#statusEndpointIsMappedAsGet is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test
- ⚠ **C-0045** `PaymentServiceTest` · inputs_outputs · L3 · modified — Test PaymentServiceTest#rejectsZeroMaxAttempts is not_compilable on head (base: not_compilable)
  - limitation: Observed only for the inputs in this test

## Failure and concurrency behaviour

**POST /orders**

- **C-0019** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L2 · introduced — Catches InterruptedException around Sleeper.sleep(..) and rethrows
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
- **C-0020** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L1 · introduced — New early exit: if `attempt >= maxAttempts` (inside catch (ProviderTimeoutException)) -> throw ProviderTimeoutException
- **C-0021** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L2 · introduced — On ProviderTimeoutException, retries PaymentGateway.submit(..) while `unbounded`; backoff: fixed delay
  - assumes: Retrying PaymentGateway.submit(..) is safe only if the provider handles repeated submissions idempotently (not analysed)
  - limitation: Retry count is not a compile-time constant
  - limitation: Not exercised with concurrent requests
- **C-0022** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L1 · introduced — Throws ProviderTimeoutException inside catch (InterruptedException)

**internal (no HTTP entry point reaches it)**

- **C-0005** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · failure_behaviour · L1 · introduced — New early exit: if `initialBackoffMillis < 0` -> throw IllegalArgumentException
- **C-0006** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · failure_behaviour · L1 · introduced — New early exit: if `maxAttempts < 1` -> throw IllegalArgumentException
- ⚠ **C-0037** `OrderService.refund(String)` · failure_behaviour · L2 · introduced — Catches RuntimeException around AuditLogger.record(..) and swallows it (no rethrow, no fallback value)
  - limitation: Callers can no longer observe failures of AuditLogger.record(..)
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: OrderServiceTest#refundMarksOrderRefunded (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#refundOfUnknownOrderFails (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#refundRejectedWhenAlreadyRefunded (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#refundRejectedWhenOrderNotPaid (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#successfulRefundIsAudited (base: pass, head: not_compilable)
- **C-0038** `OrderService.refund(String)` · failure_behaviour · L1 · introduced — New early exit: if `order.getStatus() != Order.Status.PAID` -> throw IllegalStateException; skips Order.setStatus(..), OrderRepository.save(..), AuditLogger.record(..) on that path
  - observed in: OrderServiceTest#refundMarksOrderRefunded (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#refundOfUnknownOrderFails (base: pass, head: not_compilable)
  - observed in: OrderServiceTest#refundRejectedWhenAlreadyRefunded (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#refundRejectedWhenOrderNotPaid (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails (base: fail, head: not_compilable)
  - observed in: OrderServiceTest#successfulRefundIsAudited (base: pass, head: not_compilable)

## State and side effects

**POST /orders**

- ⚠ **C-0016** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · removed — Makes an external call via PaymentGateway.submit(..) on every path — no longer happens
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#defaultsToThreeAttempts (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess (base: not_compilable, head: not_compilable)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: not_compilable)
- **C-0018** `PaymentService.submitWithRetry(ChargeRequest)` · side_effect · L1 · introduced — Makes an external call via PaymentGateway.submit(..) only inside loop (forever)
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed

## Downstream impact (1 hop)

- `PaymentService(PaymentGateway, AuditLogger, int, long)` called by PaymentService(PaymentGateway, AuditLogger) [changed, analysed]
- `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` called by PaymentService(PaymentGateway, AuditLogger, int, long) [changed, analysed]
- `PaymentService.charge(ChargeRequest)` called by OrderService.placeOrder(String, long, String, String) [changed, analysed]
- `PaymentService.submitWithRetry(ChargeRequest)` called by PaymentService.charge(ChargeRequest) [changed, analysed]
- `OrderService.findOrder(String)` called by OrderController.status(String) [changed, analysed]
- `OrderService.placeOrder(String, long, String, String)` called by OrderController.create(CreateOrder) [unchanged, listed only]

## Differential execution

- tests executed on base and head: 22
- unchanged and passing: 0
- outcome changed: 22 (see L3 claims)

## Agent context (context only)

- actions attempted / completed: 16 / 16
- changed files verified after the agent's last edit: 3 of 3

## Audit

- C-0001 PaymentService(PaymentGateway, AuditLogger) · every-path: survived: no early exit precedes the call
- C-0003 PaymentService(PaymentGateway, AuditLogger, int, long) · every-path: survived: no early exit precedes the call
- C-0015 PaymentService.charge(ChargeRequest) · every-path: refuted and narrowed: 'Calls PaymentService.submitWithRetry(..) on every path'
- C-0024 OrderService.findOrder(String) · every-path: survived: no early exit precedes the call
- C-0043 OrderController.status(String) · every-path: survived: no early exit precedes the call
