# Mutation sensitivity results

- live mutants: 36 (stillborn, i.e. not compiling: 9)
- visible in the VBE (static claims or test evidence): **33 (91.7%)**
- visible through static claims alone: 77.8%
- visible through the existing tests alone: 66.7%
- deterministic re-run produced an identical VBE id: true

| Operator | Live | Visible | Static | Tests |
|---|---:|---:|---:|---:|
| ARITHMETIC | 3 | 2 | 1 | 2 |
| BOUNDARY | 2 | 2 | 2 | 2 |
| CHANGE_CONSTANT | 5 | 4 | 2 | 3 |
| DELETE_CALL | 7 | 6 | 6 | 3 |
| DELETE_STATE_UPDATE | 4 | 4 | 2 | 3 |
| DROP_ANNOTATION | 3 | 3 | 3 | 0 |
| NEGATE_CONDITION | 5 | 5 | 5 | 5 |
| NEGATE_EQUALITY | 2 | 2 | 2 | 2 |
| REMOVE_GUARD | 3 | 3 | 3 | 3 |
| SWALLOW_EXCEPTION | 2 | 2 | 2 | 1 |

## Silent mutants (missed by the VBE)

- `M-002` CHANGE_CONSTANT in `PaymentService.<init>`: literal 3 -> 4 (line 19)
- `M-022` DELETE_CALL in `PaymentService.charge`: delete call `Thread.currentThread().interrupt();` (line 46)
- `M-035` ARITHMETIC in `OrderService.placeOrder`: `ordersPlaced++` -> decrement (line 43)
