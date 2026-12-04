# Verified Behavioural Explanation

`vbe 97d8183fde5f6cf6` · base `5f6079421a73` · head `dccab73a9cfb` · witness-frontend/0.1.0 (javac 26)

> **No unknowns or gaps. Explanation-only approval stays disabled: no change class has passed the human study**

## Unknowns and gaps

None.

## Behaviour changes by operation

**GET /orders/{id}/status**

- **C-0021** `OrderService.findOrder(String)` · api_contract · L1 · introduced — New public method OrderService.findOrder(String)
- **C-0022** `OrderService.findOrder(String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findById(..) on every path
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
- **C-0037** `OrderController.status(String)` · api_contract · L1 · introduced — New HTTP endpoint GET /orders/{id}/status handled by OrderController.status(String)
  - observed in: OrderControllerTest#statusReturnsCreatedForUnpaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsNotFoundForUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsOrderStatus (base: not_compilable, head: pass)
- **C-0038** `OrderController.status(String)` · api_contract · L1 · introduced — New public method OrderController.status(String)
  - observed in: OrderControllerTest#statusReturnsCreatedForUnpaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsNotFoundForUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsOrderStatus (base: not_compilable, head: pass)
- **C-0039** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusReturnsCreatedForUnpaidOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0040** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusReturnsNotFoundForUnknownOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0041** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusReturnsOrderStatus passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.refund(String)
- **C-0042** `OrderController.status(String)` · control_flow · L1 · introduced — Calls OrderService.findOrder(..) on every path
  - observed in: OrderControllerTest#statusReturnsCreatedForUnpaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsNotFoundForUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusReturnsOrderStatus (base: not_compilable, head: pass)

**POST /orders**

- **C-0004** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#chargesThroughGateway passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0005** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#doesNotRetryOtherExceptions passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0006** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#givesUpAfterDefaultMaxAttemptsAndRethrows passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0007** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#maxAttemptsIsConfigurable passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0008** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsNonPositiveAmount passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0009** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#retriesTimeoutWithExponentialBackoffThenSucceeds passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0010** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#singleAttemptMeansNoRetry passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0011** `PaymentService.charge(ChargeRequest)` · control_flow · L1 · introduced — Calls PaymentService.submitWithRetry(..) on every path except early exits (`request.amountCents() <= 0`)
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#givesUpAfterDefaultMaxAttemptsAndRethrows (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - audit: Universal form refuted: counter-witness path leaves the method at src/main/java/com/acme/orders/payment/PaymentService.java:41-43 before reaching the call; statement narrowed
- **C-0013** `PaymentService.sleep(long)` · control_flow · L1 · introduced — New early exit: if `millis <= 0` -> return
- **C-0014** `PaymentService.sleep(long)` · control_flow · L1 · introduced — Pauses execution via Thread.sleep(..) on every path except early exits (`millis <= 0`)
  - audit: Universal form refuted: counter-witness path leaves the method at src/main/java/com/acme/orders/payment/PaymentService.java:66-68 before reaching the call; statement narrowed
- **C-0017** `PaymentService.submitWithRetry(ChargeRequest)` · control_flow · L1 · introduced — Pauses execution via PaymentService.sleep(..) only inside catch (ProviderTimeoutException)
- **C-0023** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#differentIdempotencyKeysCreateDistinctOrders passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0024** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0025** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#placedOrderIsPaid passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0026** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0027** `OrderService.placeOrder(String, long, String, String)` · control_flow · L1 · introduced — New early exit: if `existing.isPresent()` (inside if (idempotencyKey != null)) -> return existing.get(); skips OrderRepository.save(..), Order.setStatus(..) on that path
  - observed in: OrderServiceTest#differentIdempotencyKeysCreateDistinctOrders (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#placedOrderIsPaid (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: not_compilable, head: pass)
- **C-0028** `OrderService.placeOrder(String, long, String, String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findByIdempotencyKey(..) only inside if (idempotencyKey != null)
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
  - observed in: OrderServiceTest#differentIdempotencyKeysCreateDistinctOrders (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#nullIdempotencyKeyIsNeverDeduplicated (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#placedOrderIsPaid (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: not_compilable, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0001** `PaymentService(PaymentGateway, AuditLogger, int, long)` · api_contract · L1 · modified — Constructor dependencies changed: PaymentService(PaymentGateway, AuditLogger) -> PaymentService(PaymentGateway, AuditLogger, int, long)
- **C-0029** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#auditFailureDoesNotBlockRefund passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0030** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#refundMarksOrderRefunded passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0031** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#refundRejectsAlreadyRefundedOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0032** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#refundRejectsUnknownOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0033** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderServiceTest#refundRejectsUnpaidOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0043** `OrderControllerTest` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusIsMappedToGetOrdersIdStatus passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0044** `PaymentServiceTest` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsZeroMaxAttempts passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test

## Failure and concurrency behaviour

**POST /orders**

- **C-0015** `PaymentService.sleep(long)` · failure_behaviour · L2 · introduced — Catches InterruptedException around Thread.sleep(..) and rethrows
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
- **C-0016** `PaymentService.sleep(long)` · failure_behaviour · L1 · introduced — Throws IllegalStateException inside catch (InterruptedException)
- **C-0019** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L1 · introduced — New early exit: if `attempt >= maxAttempts` (inside catch (ProviderTimeoutException)) -> throw ProviderTimeoutException
- **C-0020** `PaymentService.submitWithRetry(ChargeRequest)` · failure_behaviour · L2 · introduced — On ProviderTimeoutException, retries PaymentGateway.submit(..) while `unbounded`; backoff: fixed delay
  - assumes: Retrying PaymentGateway.submit(..) is safe only if the provider handles repeated submissions idempotently (not analysed)
  - limitation: Retry count is not a compile-time constant
  - limitation: Not exercised with concurrent requests

**internal (no HTTP entry point reaches it)**

- **C-0002** `PaymentService(PaymentGateway, AuditLogger, int, long)` · failure_behaviour · L1 · introduced — New early exit: if `initialBackoffMs < 0` -> throw IllegalArgumentException
- **C-0003** `PaymentService(PaymentGateway, AuditLogger, int, long)` · failure_behaviour · L1 · introduced — New early exit: if `maxAttempts < 1` -> throw IllegalArgumentException
- ⚠ **C-0035** `OrderService.refund(String)` · failure_behaviour · L2 · introduced — Catches RuntimeException around AuditLogger.record(..) and swallows it (no rethrow, no fallback value)
  - limitation: Callers can no longer observe failures of AuditLogger.record(..)
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundMarksOrderRefunded (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsAlreadyRefundedOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnpaidOrder (base: not_compilable, head: pass)
- **C-0036** `OrderService.refund(String)` · failure_behaviour · L1 · introduced — New early exit: if `order.getStatus() != Order.Status.PAID` -> throw IllegalStateException; skips Order.setStatus(..), OrderRepository.save(..), AuditLogger.record(..), Logger.log(..) on that path
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundMarksOrderRefunded (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsAlreadyRefundedOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnpaidOrder (base: not_compilable, head: pass)

## State and side effects

**POST /orders**

- ⚠ **C-0012** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · removed — Makes an external call via PaymentGateway.submit(..) on every path — no longer happens
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#doesNotRetryOtherExceptions (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#givesUpAfterDefaultMaxAttemptsAndRethrows (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
- **C-0018** `PaymentService.submitWithRetry(ChargeRequest)` · side_effect · L1 · introduced — Makes an external call via PaymentGateway.submit(..) only inside loop (forever)
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed

**internal (no HTTP entry point reaches it)**

- **C-0034** `OrderService.refund(String)` · side_effect · L1 · introduced — Records a log/audit entry via Logger.log(..) only inside catch (RuntimeException)
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundMarksOrderRefunded (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsAlreadyRefundedOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnknownOrder (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#refundRejectsUnpaidOrder (base: not_compilable, head: pass)

## Downstream impact (1 hop)

- `PaymentService.charge(ChargeRequest)` called by OrderService.placeOrder(String, long, String, String) [changed, analysed]
- `PaymentService.sleep(long)` called by PaymentService.submitWithRetry(ChargeRequest) [changed, analysed]
- `PaymentService.submitWithRetry(ChargeRequest)` called by PaymentService.charge(ChargeRequest) [changed, analysed]
- `OrderService.findOrder(String)` called by OrderController.status(String) [changed, analysed]
- `OrderService.placeOrder(String, long, String, String)` called by OrderController.create(CreateOrder) [unchanged, listed only]

## Differential execution

- tests executed on base and head: 21
- unchanged and passing: 0
- outcome changed: 21 (see L3 claims)

## Agent context (context only)

- actions attempted / completed: 15 / 15
- changed files verified after the agent's last edit: 3 of 3

## Audit

- C-0011 PaymentService.charge(ChargeRequest) · every-path: refuted and narrowed: 'Calls PaymentService.submitWithRetry(..) on every path'
- C-0014 PaymentService.sleep(long) · every-path: refuted and narrowed: 'Pauses execution via Thread.sleep(..) on every path'
- C-0022 OrderService.findOrder(String) · every-path: survived: no early exit precedes the call
- C-0042 OrderController.status(String) · every-path: survived: no early exit precedes the call
