# Many services, many repositories: results

Witness reads each repository on its own, writes down the contracts every service **provides** (HTTP routes,
gRPC methods, message handlers) and **calls** (URLs, gRPC clients, published messages), and links a calling
function in one service to the function serving it in another. A link is made only on an exact match:
same host and service, same path, same method, same gRPC service and method, same queue or event type.
Anything ambiguous stays unlinked.

Five open-source microservice systems, cloned at the commits in `results.json`. No AI was used.

| System | Layout | Services | Links | Service pairs | Unlinked | Time |
|---|---|---:|---:|---:|---:|---:|
| Online Boutique (Google) | 1 repo, 5 languages, gRPC | 12 | 20 | 14 | 0 | 0.4s |
| Sock Shop (Weaveworks) | **8 separate repos**, Node / Java / Go, HTTP + RabbitMQ | 8 | 32 | 5 | 0 | 0.6s |
| train-ticket (Fudan) | 1 repo, 41 Java services, HTTP | 50 | 153 | 89 | 2 | 3.0s |
| eShop (Microsoft) | 1 repo, .NET, HTTP + gRPC + event bus | 19 | 31 | 14 | 0 | 1.0s |
| PetClinic (Spring) | 1 repo, Spring Cloud | 8 | 3 | 3 | 0 | 0.2s |

Services include libraries and tools that sit in their own folder (they provide and call nothing).
Times are for extracting every repository and joining them on a laptop.

## Are the links right?

Every link was checked by hand against the source, except train-ticket, where 40 links were picked at random.

| System | Checked | Correct |
|---|---:|---:|
| Online Boutique | all 20 | 20 |
| Sock Shop | all 32 | 32 (3 of them link to the service only, because the path is built at run time) |
| eShop | all 31 | 31 |
| PetClinic | all 3 | 3 |
| train-ticket | 40 at random | 40 |
| **Total** | **126** | **126** |

The first runs were not this clean. The audit found, and the fixes removed:
- gRPC getters taken for calls: `resp.GetAds()`;
- same-named local methods taken for rpc calls: `cs.shipOrder(...)`;
- a field read taken for a constant: `req.url`;
- a typed HTTP client picking up another project's base address;
- each event counted twice.

## What does it miss?

- **Online Boutique:** the project's published architecture has 14 service-to-service connections. Witness finds all 14.
- **train-ticket:** of 146 `restTemplate` calls outside tests, Witness found 145. The one it missed takes its base address as a parameter (`doPreserve(url, ...)` in `PollThread`).
- **Sock Shop:** `orders` calls `payment` and `shipping` through URLs built by a configuration class (`new ServiceUri(new Hostname("payment"), ...)`). Witness does not follow these, so those two connections are missing.
- **PetClinic:**
  - the gateway's routes live in YAML (Spring Cloud Gateway);
  - one service finds another through service discovery at run time.

  Neither is read yet.

## A real bug it found

In train-ticket, `ts-rebook-service` sends a **POST** to `/api/v1/orderservice/order/{id}` and to `/api/v1/orderOtherService/orderOther/{id}` (`RebookServiceImpl.deleteOrder`, line 371). Both order services accept only **GET** and **DELETE** on those paths. As written, the call cannot reach the handler, so rebooking never deletes the old order.

Each team's own tests would not show this: the caller and the route live in different services. Witness reports it as:

```
ts-rebook-service/.../RebookServiceImpl.java:371  Calls POST http://ts-order-service/api/v1/orderservice/order/{},
but method mismatch: sends POST, /api/v1/orderservice/order/{} accepts DELETE, GET.
```

## Inside the agent's loop

`witness-review agent-check` now also checks contracts. In a repository with `.witness/workspace.json` (`{"repos": ["../front-end", ...]}`), it reads the other repositories too. Two examples, each an uncommitted edit an agent might make:

- **train-ticket (one repository, 41 services):** rename the route `GET /order/{orderId}` in `ts-order-service`. The brief lists the 4 other services whose calls will now fail, with the lines. Time: 1.9s.
- **Sock Shop (separate repositories):** in `carts`, change `POST /carts/{id}/items` to `PUT` and change what `getItems` returns. The brief names `front-end/api/cart/index.js:90`, which still sends POST, and `front-end/api/cart/index.js:16`, which reads the changed `getItems`. Time: 1.2s.

The agent never opened those files, and in the Sock Shop case they are in another repository.

Reproduce: `python eval/multirepo/bench.py CLONES_DIR --clone`.
