# Verified Behavioural Explanation

`vbe 77e997907710fe3d` · base `5f6079421a73` · head `c9e93aa9124e` · witness-frontend/0.1.0 (javac 26)

> **No unknowns or gaps. Explanation-only approval stays disabled: no change class has passed the human study**

## Unknowns and gaps

None.

## Behaviour changes by operation

**GET /orders/{id}/status**

- **C-0024** `OrderService.findOrder(String)` · api_contract · L1 · introduced — New public method OrderService.findOrder(String)
- **C-0025** `OrderService.findOrder(String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findById(..) on every path
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
- **C-0036** `OrderController.status(String)` · api_contract · L1 · introduced — New HTTP endpoint GET /orders/{id}/status handled by OrderController.status(String)
  - observed in: OrderControllerTest#statusOfPaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)
- **C-0037** `OrderController.status(String)` · api_contract · L1 · introduced — New public method OrderController.status(String)
  - observed in: OrderControllerTest#statusOfPaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)
- **C-0038** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusOfPaidOrder passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0039** `OrderController.status(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusOfUnknownOrderIsNotFound passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0040** `OrderController.status(String)` · control_flow · L1 · introduced — Calls OrderService.findOrder(..) on every path
  - observed in: OrderControllerTest#statusOfPaidOrder (base: not_compilable, head: pass)
  - observed in: OrderControllerTest#statusOfUnknownOrderIsNotFound (base: not_compilable, head: pass)

**POST /orders**

- **C-0007** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#chargesThroughGateway passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0008** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0009** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0010** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#maxAttemptsIsConfigurable passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0011** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#otherExceptionsAreNotRetried passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0012** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsNonPositiveAmount passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0013** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0014** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#singleAttemptMeansNoRetry passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0015** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#unsuccessfulResultIsNotRetried passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0016** `PaymentService.charge(ChargeRequest)` · control_flow · L1 · introduced — Calls PaymentService.pause(..) only inside catch (ProviderTimeoutException)
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#otherExceptionsAreNotRetried (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#unsuccessfulResultIsNotRetried (base: not_compilable, head: pass)
- **C-0021** `PaymentService.pause(long, ProviderTimeoutException)` · control_flow · L1 · introduced — Pauses execution via Sleeper.sleep(..) on every path
  - assumes: Dispatches through interface Sleeper; the implementation wired at runtime (DI) was not analysed
- **C-0026** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging fails on base and passes on head
  - limitation: Observed only for the inputs in this test
- **C-0027** `OrderService.placeOrder(String, long, String, String)` · control_flow · L1 · introduced — New early exit: if `existing.isPresent()` (inside if (idempotencyKey != null)) -> return existing.get(); skips OrderRepository.save(..), Order.setStatus(..) on that path
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: pass)
- **C-0028** `OrderService.placeOrder(String, long, String, String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findByIdempotencyKey(..) only inside if (idempotencyKey != null)
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
  - observed in: OrderServiceTest#repeatedIdempotencyKeyReturnsExistingOrderWithoutCharging (base: fail, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0001** `PaymentService(PaymentGateway, AuditLogger)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0002** `PaymentService(PaymentGateway, AuditLogger, int, long)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long) (dependency wiring for bean PaymentService)
- **C-0003** `PaymentService(PaymentGateway, AuditLogger, int, long)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0004** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper) (dependency wiring for bean PaymentService)
- **C-0029** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#auditFailureDoesNotBlockRefund fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0030** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#cannotRefundTwice fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0031** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#cannotRefundUnpaidOrder fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0032** `OrderService.refund(String)` · inputs_outputs · L3 · modified — New behaviour exercised: test OrderControllerTest#statusReflectsRefund passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderController.status(String)
- **C-0041** `PaymentServiceTest` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentServiceTest#rejectsZeroMaxAttempts passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test

## Failure and concurrency behaviour

**POST /orders**

- **C-0019** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L1 · introduced — New early exit: if `attempt >= maxAttempts` (inside catch (ProviderTimeoutException)) -> throw ProviderTimeoutException
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#otherExceptionsAreNotRetried (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#unsuccessfulResultIsNotRetried (base: not_compilable, head: pass)
- **C-0020** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L2 · introduced — On ProviderTimeoutException, retries PaymentGateway.submit(..) while `unbounded`; backoff: none
  - assumes: Retrying PaymentGateway.submit(..) is safe only if the provider handles repeated submissions idempotently (not analysed)
  - limitation: Retry count is not a compile-time constant
  - limitation: Not exercised with concurrent requests
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#otherExceptionsAreNotRetried (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#unsuccessfulResultIsNotRetried (base: not_compilable, head: pass)
- **C-0022** `PaymentService.pause(long, ProviderTimeoutException)` · failure_behaviour · L2 · introduced — Catches InterruptedException around Sleeper.sleep(..) and rethrows
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
- **C-0023** `PaymentService.pause(long, ProviderTimeoutException)` · failure_behaviour · L1 · introduced — Throws ProviderTimeoutException inside catch (InterruptedException)

**internal (no HTTP entry point reaches it)**

- **C-0005** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · failure_behaviour · L1 · introduced — New early exit: if `initialBackoffMs < 0` -> throw IllegalArgumentException
- **C-0006** `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` · failure_behaviour · L1 · introduced — New early exit: if `maxAttempts < 1` -> throw IllegalArgumentException
- ⚠ **C-0034** `OrderService.refund(String)` · failure_behaviour · L2 · introduced — Catches RuntimeException around AuditLogger.record(..) and swallows it (no rethrow, no fallback value)
  - limitation: Callers can no longer observe failures of AuditLogger.record(..)
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: OrderControllerTest#statusReflectsRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundTwice (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundUnpaidOrder (base: fail, head: pass)
- **C-0035** `OrderService.refund(String)` · failure_behaviour · L1 · introduced — New early exit: if `order.getStatus() != Order.Status.PAID` -> throw IllegalStateException; skips Order.setStatus(..), OrderRepository.save(..), AuditLogger.record(..), Logger.log(..) on that path
  - observed in: OrderControllerTest#statusReflectsRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundTwice (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundUnpaidOrder (base: fail, head: pass)

## State and side effects

**POST /orders**

- **C-0017** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · modified — Makes an external call via PaymentGateway.submit(..): was on every path, now only inside loop (forever)
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#otherExceptionsAreNotRetried (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#unsuccessfulResultIsNotRetried (base: not_compilable, head: pass)
- **C-0018** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · modified — Records a log/audit entry via AuditLogger.record(..): was on every path, now only inside loop (forever)
  - observed in: PaymentServiceTest#chargesThroughGateway (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#defaultMaxAttemptsIsThreeAndLastTimeoutIsRethrown (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#interruptDuringBackoffStopsRetryingAndKeepsInterruptFlag (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#maxAttemptsIsConfigurable (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#otherExceptionsAreNotRetried (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#rejectsNonPositiveAmount (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#retriesTimeoutsWithExponentialBackoffThenSucceeds (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#singleAttemptMeansNoRetry (base: not_compilable, head: pass)
  - observed in: PaymentServiceTest#unsuccessfulResultIsNotRetried (base: not_compilable, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0033** `OrderService.refund(String)` · side_effect · L1 · introduced — Records a log/audit entry via Logger.log(..) only inside catch (RuntimeException)
  - observed in: OrderControllerTest#statusReflectsRefund (base: not_compilable, head: pass)
  - observed in: OrderServiceTest#auditFailureDoesNotBlockRefund (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundTwice (base: fail, head: pass)
  - observed in: OrderServiceTest#cannotRefundUnpaidOrder (base: fail, head: pass)

## Downstream impact (1 hop)

- `PaymentService(PaymentGateway, AuditLogger, int, long, Sleeper)` called by PaymentService(PaymentGateway, AuditLogger) [changed, analysed]; PaymentService(PaymentGateway, AuditLogger, int, long) [changed, analysed]
- `PaymentService.charge(ChargeRequest)` called by OrderService.placeOrder(String, long, String, String) [changed, analysed]
- `PaymentService.pause(long, ProviderTimeoutException)` called by PaymentService.charge(ChargeRequest) [changed, analysed]
- `OrderService.findOrder(String)` called by OrderController.status(String) [changed, analysed]
- `OrderService.placeOrder(String, long, String, String)` called by OrderController.create(CreateOrder) [unchanged, listed only]

## Differential execution

- tests executed on base and head: 22
- unchanged and passing: 5
- outcome changed: 17 (see L3 claims)

## Agent context (context only)

- actions attempted / completed: 14 / 14
- changed files verified after the agent's last edit: 3 of 3

## Audit

- C-0001 PaymentService(PaymentGateway, AuditLogger) · every-path: survived: no early exit precedes the call
- C-0003 PaymentService(PaymentGateway, AuditLogger, int, long) · every-path: survived: no early exit precedes the call
- C-0021 PaymentService.pause(long, ProviderTimeoutException) · every-path: survived: no early exit precedes the call
- C-0025 OrderService.findOrder(String) · every-path: survived: no early exit precedes the call
- C-0040 OrderController.status(String) · every-path: survived: no early exit precedes the call
