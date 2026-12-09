# Verified Behavioural Explanation

`vbe eb27f0acc8c00212` · base `5f6079421a73` · head `1c7ea34d519b` · witness-frontend/0.1.0 (javac 26)

> **No unknowns or gaps. Explanation-only approval stays disabled: no change class has passed the human study**

## Unknowns and gaps

None.

## Behaviour changes by operation

**GET /orders/{id}/status**

- **C-0023** `OrderService.findOrder(String)` · api_contract · L1 · introduced — New public method OrderService.findOrder(String)
- **C-0024** `OrderService.findOrder(String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findById(..) on every path
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
- **C-0033** `OrderController.status(String)` · api_contract · L1 · introduced — New HTTP endpoint GET /orders/{id}/status handled by OrderController.status(String)
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)
- **C-0034** `OrderController.status(String)` · api_contract · L1 · introduced — New public method OrderController.status(String)
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)
- **C-0035** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusOfExistingOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.refund(String)
- **C-0036** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusOfUnknownOrderIsNotFound passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0037** `OrderController.status(String)` · control_flow · L1 · introduced — Calls OrderService.findOrder(..) on every path
  - observed in: OrderControllerTest#statusOfExistingOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)

**POST /orders**

- **C-0007** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#chargesThroughGateway passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0008** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#defaultsToThreeAttempts passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0009** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#doesNotRetryOtherExceptions passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0010** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0011** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0012** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsNonPositiveAmount passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0013** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0014** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#singleAttemptMeansNoRetry passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0015** `PaymentService.charge(ChargeRequest)` · control_flow · L1 · introduced — Calls PaymentService.submitWithRetry(..) on every path except early exits (`request.amountCents() <= 0`)
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultsToThreeAttempts (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - audit: Universal form refuted: counter-witness path leaves the method at src/main/java/com/acme/orders/payment/PaymentService.java:54-56 before reaching the call; statement narrowed
- **C-0017** `PaymentService.submitWithRetry(ChargeRequest)` · control_flow · L1 · introduced — Pauses execution via Sleeper.sleep(..) only inside catch (ProviderTimeoutException)
  - assumes: Dispatches through interface Sleeper; the implementation wired at runtime (DI) was not analysed
- **C-0025** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging fails on base and passes on head
  - limitation: Observed only for the inputs in this test
- **C-0026** `OrderService.placeOrder(String, long, String, String)` · control_flow · L1 · introduced — New early exit: if `existing.isPresent()` (inside if (idempotencyKey != null)) -> return existing.get(); skips OrderRepository.save(..), Order.setStatus(..) on that path
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: pass)
- **C-0027** `OrderService.placeOrder(String, long, String, String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findByIdempotencyKey(..) only inside if (idempotencyKey != null)
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0001** `PaymentService(PaymentGateway, AuditLogger)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0002** `PaymentService(PaymentGateway, AuditLogger, int, long)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long) (dependency wiring for bean PaymentService)
- **C-0003** `PaymentService(PaymentGateway, AuditLogger, int, long)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0004** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper) (dependency wiring for bean PaymentService)
- **C-0028** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#refundRejectedWhenAlreadyRefunded fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0029** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#refundRejectedWhenOrderNotPaid fails on base and passes on head
  - limitation: Observed only for the inputs in this test
- **C-0030** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0038** `OrderControllerTest` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusEndpointIsMappedAsGet passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0039** `PaymentServiceTest` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsZeroMaxAttempts passes on head (does not compile against base)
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
- ⚠ **C-0031** `OrderService.refund(String)` · failure_behaviour · L2 · introduced — Catches RuntimeException around AuditLogger.record(..) and swallows it (no rethrow, no fallback value)
  - limitation: Callers can no longer observe failures of AuditLogger.record(..)
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: OrderServiceTest#refundRejectedWhenAlreadyRefunded (base: fail, head: pass)
  - observed in: OrderServiceTest#refundRejectedWhenOrderNotPaid (base: fail, head: pass)
  - observed in: OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails (base: fail, head: pass)
- **C-0032** `OrderService.refund(String)` · failure_behaviour · L1 · introduced — New early exit: if `order.getStatus() != Order.Status.PAID` -> throw IllegalStateException; skips Order.setStatus(..), OrderRepository.save(..), AuditLogger.record(..) on that path
  - observed in: OrderServiceTest#refundRejectedWhenAlreadyRefunded (base: fail, head: pass)
  - observed in: OrderServiceTest#refundRejectedWhenOrderNotPaid (base: fail, head: pass)
  - observed in: OrderServiceTest#refundSucceedsAndIsRecordedEvenWhenAuditFails (base: fail, head: pass)

## State and side effects

**POST /orders**

- ⚠ **C-0016** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · removed — Makes an external call via PaymentGateway.submit(..) on every path — no longer happens
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultsToThreeAttempts (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#givesUpAfterMaxAttemptsAndRethrowsTimeout (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffUntilSuccess (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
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
- unchanged and passing: 6
- outcome changed: 16 (see L3 claims)

## Agent context (context only)

- actions attempted / completed: 16 / 16
- changed files verified after the agent's last edit: 3 of 3

## Audit

- C-0001 PaymentService(PaymentGateway, AuditLogger) · every-path: survived: no early exit precedes the call
- C-0003 PaymentService(PaymentGateway, AuditLogger, int, long) · every-path: survived: no early exit precedes the call
- C-0015 PaymentService.charge(ChargeRequest) · every-path: refuted and narrowed: 'Calls PaymentService.submitWithRetry(..) on every path'
- C-0024 OrderService.findOrder(String) · every-path: survived: no early exit precedes the call
- C-0037 OrderController.status(String) · every-path: survived: no early exit precedes the call
