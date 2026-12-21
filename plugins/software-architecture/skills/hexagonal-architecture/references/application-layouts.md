# Frontend and backend layouts

These layouts and extraction triggers are recommendations. Use the names that
fit the product and keep framework-required entry points where they belong.
For the reasoning behind the boundaries, see [design and review](design-review.md).

## Start with the code the application needs

A small shop can list orders with one screen and one read endpoint. Keep a direct
query in the handler and the fetch and mapping close to the screen while each
has one caller and the code is straightforward. Add a use case when cancellation
introduces a state transition that every writer must respect.

```text
web/
  routes/orders
  orders/screen
  orders/list-orders-api
  orders/screen.test
api/
  routes/list-orders
  orders/list-orders-query
  orders/list-orders.test
  composition
contracts/
  orders.openapi.yaml
```

Look at recent diffs and test fixtures. When changes to cancellation and order
search repeatedly touch the same handler, service, and broad test fixture, give
the operations their own entry points and tests within Orders. Split further by
capability when changes have separate owners, language, or dependencies. Keep
short, cohesive modules together. File counts and line counts give little
information about where a boundary belongs. A modular application can keep one
deployment. A monorepo can place the same trees under `apps/web` and `apps/api`
and expose contracts through a workspace package when multiple consumers need it.

## Frontend

```text
web/
  app/composition
  routes/orders
  features/
    orders/
      public
      screen
      order-list
      cancel-dialog
      cancel-dialog.test
      order-filters
      orders-state
      orders-state.test
      orders-api
      orders-api.test
    catalog/public
  shared/
    ui/
      button
      dialog
      feedback
    http/transport
```

- The route binds URL and navigation to the feature's public screen. App
  composition supplies the HTTP transport and server-state cache. Each feature
  owns its screens, product-specific UI, and public entry point. Other
  capabilities use that entry point when they need it.
- Imports flow from app and routes to feature public entry points, then from
  feature internals to shared UI, transport, or the wire contract. Shared UI
  owns visual primitives and generic states such as loading, empty, and error.
  It accepts content, state, and callbacks through its public API. The Orders
  feature supplies the cancellation eligibility message and retry action.
  Keep all feature imports out of shared UI.
- Keep an open dialog and its unsaved text local. Store shareable filters and
  pagination in the URL and derive the query from them. The server owns order
  status. Read it through the cache and keep pending and failed mutations in
  the feature. After a successful cancellation, invalidate or reconcile the
  affected order detail and filtered lists, including lists the order leaves.
  On rejection, keep the server's status and let the user act on the error.
  If the server publishes order events, use them to invalidate affected
  queries or reconcile them with authoritative revisions. A detail update may
  change membership in filtered lists. Refetch on reconnect after missed events
  and use the cache's staleness policy to recover when updates stop arriving.
  A straightforward screen can call its API module directly with no use-case
  layer or extra interface.
- The API mapper translates wire DTOs and problem responses into the feature's
  data and errors. The transport handles request mechanics such as headers
  and cancellation signals. Put shared transport behavior there once multiple
  callers need the same policy. Keep product-specific error interpretation in
  the owning feature.
- Test dialog behavior with a fake cancellation callback, URL parsing and
  updates at the route boundary, DTO and error mapping with a stubbed
  transport, and cache reconciliation at the feature boundary. Exercise one
  routed cancellation flow against the API to cover the actual integration.

## Backend

```text
api/
  composition
  orders/
    domain/
      order
      order.test
    application/
      cancel-order
      cancel-order.test
      list-orders
      list-orders.test
      order-repository
      order-list-query
    adapters/
      http/
        cancel-order
        cancel-order.test
        list-orders
        list-orders.test
      persistence/
        order-store
        order-store.integration.test
        order-list-reader
        order-list-reader.integration.test
  catalog/
    application/
    adapters/
contracts/
  orders.openapi.yaml
```

- Composition registers HTTP handlers and builds each operation with the
  adapters it needs. HTTP adapters map request data into commands or query
  inputs and map outcomes into documented HTTP responses. The application
  imports the domain and declares the capabilities it needs from the outside.
  The domain owns the rule that a shipped order cannot be cancelled.
- `CancelOrder` loads and saves the Order aggregate through `OrderRepository`.
  Preserve the invariant during concurrent writes, for example by checking
  the aggregate revision when saving and returning the documented conflict
  if it changed. `ListOrders` uses `OrderListQuery` for the projected rows and
  pagination. These are separate contracts even when both implementations use
  the same database. Design the aggregate around its invariant and the query
  around its consumer. See [DDD repositories](../../domain-driven-design/SKILL.md#repositories).
- Persistence adapters implement the ports and map stored records at the
  edge. If an operation needs a clock or an external provider, wire that
  dependency for the operation that uses it. Keep application and domain
  imports free of adapter, database, HTTP framework, and wire types.
- Use-case tests call each operation through its own callable. Listing needs
  a query fake. Cancellation needs a repository fake and separate tests for
  allowed and disallowed transitions. Test persistence against a test store,
  including stale writes after a competing shipment. Use HTTP mapping tests
  with a stub operation to verify validation, status, and response shape.
  The colocated tests shown here can live under a mirrored test tree if the
  runner requires one. Keep global fixtures for genuinely shared setup such
  as starting the test database. Let each operation seed only the data it needs.

## Contracts and sharing

The API publishes the [OpenAPI wire contract](../../rest-api-design/SKILL.md#openapi-31-as-the-contract).
Publish or generate client DTOs from it and map at both edges. The backend
application owns its operation and port signatures. The frontend feature owns
its view data and public UI API. Cross-capability calls go through the owning
capability's public contract. Extract shared behavior when multiple consumers
need the same semantics and should change together, for example consistent HTTP
request handling. Similar-looking forms with different validation or lifecycle
rules can evolve independently.

## Work one extraction at a time

**Before.** An Orders screen in `routes/orders` mixes filters, cancellation,
and fetching. The backend `OrderService` mixes listing and cancellation. Its
list tests boot the cancellation writer and populate mutable aggregates.
Changing a filter alters the route and forces cancellation fixtures to change.

**After.** First pin the existing list and cancellation behavior at the HTTP
and routed screen boundaries. Move listing to `application/list-orders` and
inject `OrderListQuery`. Keep the old dispatch path delegating to the new
callable until callers are moved. Give listing its own HTTP adapter test and
query fixture. On the frontend, move the screen and its state into the Orders
feature behind the same route. Extract URL filters and verify existing links.
Move cancellation separately once its callers and test setup are identified.
Keep route paths, request and response shapes, error semantics, and existing
imports used by outside callers working through the moves.

Trace realistic follow-up changes against the resulting layout:

| Change | Frontend path and checks | Backend path and checks |
|---|---|---|
| Keep focus in the cancellation dialog while submitting | `cancel-dialog` and its interaction test. Run the Orders screen flow. If shared `dialog` changes, run its other consumers. | No backend change. |
| Add a shareable status filter to the list | Route binding, `order-filters`, query/cache key in `orders-state`, and `orders-api` mapping. Check deep links, back navigation, and filtered-list reconciliation. | Optional filter in the existing OpenAPI contract and HTTP mapping, then `list-orders`, `order-list-query`, and `order-list-reader`. Check the old default and new filter against the real store. Cancellation tests keep their own setup. |
| Refresh after an order event or a lost connection | `orders-state` tests cover a status event, the resulting list membership change, and a refetch on reconnect. Check that a late response cannot restore an older revision. | Use the existing event contract if the API already publishes order changes. If adding it, test publication after the write commits and preserve existing HTTP contracts. |
| Reject cancellation after shipment | Keep the existing conflict mapping and test the dialog feedback and cached status on failure. | Change the Order invariant and `cancel-order` behavior. Verify the transition, stale write, and mapped conflict. The list projection can keep reading shipped orders. |

In review, ask which unrelated files or fixtures appeared in the last few
changes, why each import crosses a boundary, and whether a focused test needs
an unrelated provider or write path. Run focused tests and tests of affected
consumers of changed contracts, shared modules, or composition, including
transitive dependents where relevant. Check wire compatibility with the
previous contract and run end-to-end checks for changed flows. Widen the test
scope when the impact is uncertain. Keep required full-suite gates at the
stage specified by the repository's existing policy. Keep the behavior move
and any contract change reviewable as separate steps.
