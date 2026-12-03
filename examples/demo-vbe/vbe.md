# Verified Behavioural Explanation

`vbe cba0e392b133fabf` · base `5f6079421a73` · head `8ca7ac722c62` · witness-frontend/0.1.0 (javac 21)

> **Needs targeted inspection: 2 unknowns, 0 coverage gaps**

## Unknowns and gaps

- **C-0015** `DiscountPluginLoader.load(String)` Uses reflection (Class.forName, Class.getDeclaredConstructor, Constructor.newInstance): the type and behaviour invoked cannot be established statically (src/main/java/com/acme/orders/promo/DiscountPluginLoader.java:9, src/main/java/com/acme/orders/promo/DiscountPluginLoader.java:10)
- **C-0024** `OrderService.placeOrder(String, long, String, String)` Writes shared mutable field OrderService.ordersPlaced of a singleton bean without synchronization; thread-safety not established (src/main/java/com/acme/orders/service/OrderService.java:43)

## Behaviour changes by operation

**GET /orders/{id}/status**

- **C-0030** `OrderController.status(String)` · api_contract · L1 · introduced — New HTTP endpoint GET /orders/{id}/status handled by OrderController.status(String)
- **C-0031** `OrderController.status(String)` · api_contract · L1 · introduced — New public method OrderController.status(String)
- **C-0032** `OrderController.status(String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findById(..) on every path
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed

**POST /orders**

- **C-0003** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentRetryTest#givesUpAfterMaxAttempts passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0004** `PaymentService.charge(ChargeRequest)` · inputs_outputs · L3 · modified — New behaviour exercised: test PaymentRetryTest#retriesTimeoutThenSucceeds passes on head (does not compile against base)
  - limitation: Observed only for the inputs in this test
- **C-0005** `PaymentService.charge(ChargeRequest)` · control_flow · L1 · introduced — Pauses execution via Sleeper.sleep(..) only inside catch (ProviderTimeoutException)
  - assumes: Dispatches through interface Sleeper; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0013** `PaymentService.charge(ChargeRequest)` · config_dependence · L1 · introduced — Behaviour depends on configuration ${payments.retry.max-attempts:3} (field PaymentService.maxAttempts)
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0020** `OrderService.placeOrder(String, long, String, String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#duplicateIdempotencyKeyReturnsSameOrder fails on base and passes on head
  - limitation: Observed only for the inputs in this test
- **C-0021** `OrderService.placeOrder(String, long, String, String)` · control_flow · L1 · introduced — New early exit: if `existing.isPresent()` (inside if (idempotencyKey != null)) -> return existing.get(); skips OrderRepository.save(..), Order.setStatus(..) on that path
  - observed in: OrderServiceTest#duplicateIdempotencyKeyReturnsSameOrder (base: fail, head: pass)
- **C-0022** `OrderService.placeOrder(String, long, String, String)` · data_flow · L1 · introduced — Reads from the database via OrderRepository.findByIdempotencyKey(..) only inside if (idempotencyKey != null)
  - assumes: Dispatches through interface OrderRepository; the implementation wired at runtime (DI) was not analysed
  - observed in: OrderServiceTest#duplicateIdempotencyKeyReturnsSameOrder (base: fail, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0001** `PaymentService(PaymentGateway, AuditLogger)` · control_flow · L1 · introduced — Delegates construction to PaymentService(..) (defaults are supplied there) on every path
- **C-0002** `PaymentService(PaymentGateway, AuditLogger, Sleeper, int)` · api_contract · L1 · introduced — New constructor PaymentService(PaymentGateway, AuditLogger, Sleeper, int) (dependency wiring for bean PaymentService)
- **C-0014** `DiscountPluginLoader.load(String)` · api_contract · L1 · introduced — New public method DiscountPluginLoader.load(String)
- **C-0017** `OrderService.applyPromotion(String, long)` · api_contract · L1 · introduced — New public method OrderService.applyPromotion(String, long)
- **C-0018** `OrderService.applyPromotion(String, long)` · control_flow · L1 · introduced — Calls DiscountPluginLoader.load(..) on every path
  - assumes: Callee DiscountPluginLoader.load(String) contains unanalysable code (Class.forName, Constructor.newInstance, Class.getDeclaredConstructor)
- **C-0019** `OrderService.ordersPlaced()` · api_contract · L1 · introduced — New public method OrderService.ordersPlaced()
- **C-0025** `OrderService.refund(String)` · inputs_outputs · L3 · modified — Behaviour change observed: test OrderServiceTest#refundOfRefundedOrderIsRejected fails on base and passes on head
  - limitation: Observed only for the inputs in this test
  - limitation: Test also exercises OrderService.placeOrder(String, long, String, String)
- **C-0029** `OrderController(OrderService, OrderRepository)` · api_contract · L1 · modified — Constructor dependencies changed: OrderController(OrderService) -> OrderController(OrderService, OrderRepository)

## Failure and concurrency behaviour

**POST /orders**

- **C-0009** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L2 · introduced — Catches InterruptedException around Sleeper.sleep(..) and rethrows
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0010** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L2 · introduced — On ProviderTimeoutException, retries PaymentGateway.submit(..) while `attempt <= maxAttempts`; backoff: exponential (backoffMillis *= 2)
  - assumes: Retry bound comes from configuration ${payments.retry.max-attempts:3} (field PaymentService.maxAttempts)
  - assumes: Retrying PaymentGateway.submit(..) is safe only if the provider handles repeated submissions idempotently (not analysed)
  - limitation: Retry count is not a compile-time constant
  - limitation: Not exercised with concurrent requests
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0011** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L1 · introduced — Throws ProviderTimeoutException if no earlier statement returns
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0012** `PaymentService.charge(ChargeRequest)` · failure_behaviour · L1 · introduced — Throws ProviderTimeoutException inside catch (InterruptedException)
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)

**internal (no HTTP entry point reaches it)**

- **C-0016** `DiscountPluginLoader.load(String)` · failure_behaviour · L2 · introduced — Catches ReflectiveOperationException and returns a fallback value
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
- ⚠ **C-0026** `OrderService.refund(String)` · failure_behaviour · L2 · introduced — Catches RuntimeException around AuditLogger.record(..) and swallows it (no rethrow, no fallback value)
  - limitation: Callers can no longer observe failures of AuditLogger.record(..)
  - limitation: Classifier is syntactic: logging-only blocks count as swallowing
  - observed in: OrderServiceTest#refundOfRefundedOrderIsRejected (base: fail, head: pass)
- **C-0027** `OrderService.refund(String)` · failure_behaviour · L1 · introduced — New early exit: if `order.getStatus() != Order.Status.PAID` -> throw IllegalStateException; skips Order.setStatus(..), AuditLogger.record(..), OrderRepository.save(..) on that path
  - observed in: OrderServiceTest#refundOfRefundedOrderIsRejected (base: fail, head: pass)
- **C-0028** `OrderService.refund(String)` · concurrency · L1 · introduced — Now runs inside a transaction (@Transactional)
  - assumes: Spring applies @Transactional through a proxy: only calls that enter the bean from outside are transactional
  - limitation: Atomicity also depends on OrderRepository.save(..) joining the same transaction manager
  - observed in: OrderServiceTest#refundOfRefundedOrderIsRejected (base: fail, head: pass)

## State and side effects

**POST /orders**

- **C-0006** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · introduced — Records a log/audit entry via AuditLogger.record(..) only inside loop (attempt <= maxAttempts)
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0007** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · modified — Makes an external call via PaymentGateway.submit(..): was on every path, now only inside loop (attempt <= maxAttempts)
  - assumes: Dispatches through interface PaymentGateway; the implementation wired at runtime (DI) was not analysed
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0008** `PaymentService.charge(ChargeRequest)` · side_effect · L1 · modified — Records a log/audit entry via AuditLogger.record(..): was on every path, now only inside catch (ProviderTimeoutException)
  - observed in: PaymentRetryTest#givesUpAfterMaxAttempts (base: not_compilable, head: pass)
  - observed in: PaymentRetryTest#retriesTimeoutThenSucceeds (base: not_compilable, head: pass)
- **C-0023** `OrderService.placeOrder(String, long, String, String)` · state_mutation · L1 · introduced — Mutates field OrderService.ordersPlaced
  - observed in: OrderServiceTest#duplicateIdempotencyKeyReturnsSameOrder (base: fail, head: pass)

## Downstream impact (1 hop)

- `PaymentService(PaymentGateway, AuditLogger, Sleeper, int)` called by PaymentService(PaymentGateway, AuditLogger) [changed, analysed]
- `PaymentService.charge(ChargeRequest)` called by OrderService.placeOrder(String, long, String, String) [changed, analysed]
- `DiscountPluginLoader.load(String)` called by OrderService.applyPromotion(String, long) [changed, analysed]
- `OrderService.placeOrder(String, long, String, String)` called by OrderController.create(CreateOrder) [unchanged, listed only]

## Differential execution

- tests executed on base and head: 8
- unchanged and passing: 4
- outcome changed: 4 (see L3 claims)

## Agent context (Flight Recorder, context only)

- actions attempted / completed: 9 / 8
- changed files verified after the agent's last edit: 1 of 4
- ⚠ src/main/java/com/acme/orders/promo/DiscountPluginLoader.java changed, but the trace records no agent edit to it (change made outside the recorded session)
- ⚠ src/main/java/com/acme/orders/service/OrderService.java: the only test run after the last edit (seq 9) was attempted but never completed
- ⚠ src/main/java/com/acme/orders/web/OrderController.java: the only test run after the last edit (seq 9) was attempted but never completed
- ⚠ Agent message at seq 10 reports passing tests, but 3 of 4 changed files have no completed passing run after their last edit

## Excluded as refactor-only

- `OrderController.create(CreateOrder)` (renames/layout only; normalised bodies identical)

## Audit

- C-0001 PaymentService(PaymentGateway, AuditLogger) · every-path: survived: no early exit precedes the call
- C-0018 OrderService.applyPromotion(String, long) · every-path: survived: no early exit precedes the call
- C-0028 OrderService.refund(String) · transaction-proxy: survived: no self-invocation found in OrderService
- C-0032 OrderController.status(String) · every-path: survived: no early exit precedes the call
