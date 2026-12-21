# Onion Architecture, Hexagonal Architecture, DDD and SOLID

Use these views to answer different questions about the same Orders example in
[frontend and backend layouts](application-layouts.md). The mapping and review
examples below are recommendations. The sources explain the principles.

| View | What it helps decide |
|---|---|
| Onion Architecture | Which code is central, and which way dependencies point. Put the Order model and its invariants at the center, application operations around it, and UI, storage and technology at the edge. Useful when the business model must outlive a delivery or persistence technology. [Palermo, 2008](https://jeffreypalermo.com/2008/07/the-onion-architecture-part-1/) |
| Hexagonal Architecture | How callers drive the application and how the application gets help from external systems. Useful when the same operation has several drivers or needs to be tested without its runtime technology. [Cockburn, 2005](sources.md) |
| Domain-Driven Design | What the model means and where that meaning and its invariants hold. Use the Orders language within its bounded context. Model cancellation on the aggregate when transitions must be consistent. A screen that reads and formats a status needs no copy of that model. [Evans, 2003](../../domain-driven-design/references/sources.md) |
| SOLID | Whether a component or contract can accommodate change while keeping its clients simple. Use the questions below to review observed pressures on a design. [Martin, 2020](https://blog.cleancoder.com/uncle-bob/2020/10/18/Solid-Relevance.html) |

## Map the same implementation both ways

| Part of Orders | Onion view | Hexagonal view |
|---|---|---|
| Order and its cancellation rule | Domain model at the center | Inside the application boundary |
| `CancelOrder` and `ListOrders` | Application operations around the model | Driving ports expressed by the operations' signatures |
| `OrderRepository` and `OrderListQuery` | Contracts owned by the application that needs them | Driven ports, one for aggregate access and one for the list projection |
| HTTP handlers and persistence implementations | Outer edge with dependencies inward | Driving and driven adapters respectively |
| Composition | Outer edge that selects real implementations | Wires adapters to operations |

Both views keep technology outside the rules. Onion highlights inward source
dependencies among responsibilities. Hexagonal highlights the application
boundary, with driving and driven interactions on either side. Use the same
functions, contracts, and adapters in both views. The cancellation handler
can call the existing `CancelOrder` function directly. A second interface
or a pass-through service adds no boundary when it has the same contract.

On the frontend, the cancellation dialog drives feature behavior through a
callback. The feature coordinates the update and the API mapper translates to
the wire contract. Where a feature has interaction rules worth protecting, keep
them independent of the router, network, and UI toolkit so they can be tested
directly. A plain read-only screen can render typed query data with a small
mapper. The backend remains the authority on whether cancellation is allowed.

## Review with SOLID

| Principle and question | Frontend counterexample and correction | Backend counterexample and correction |
|---|---|---|
| **Single responsibility.** Which independent change pressures reach this module? | One screen handles URL parsing, wire error decoding, and dialog interaction. Keep parsing at the route boundary, decoding in the mapper, and dialog behavior with the dialog. | `OrderService` changes for list projection and cancellation policy. Separate the query and command so their collaborators and tests can evolve independently. |
| **Open/closed.** Can a demonstrated variation be added through the existing contract? | Each screen edits a shared dialog's feature-name switch to add its own confirmation text. Pass the content and action from the caller. | Adding a second cancellation driver requires changing the operation to recognize CLI flags. Translate flags in a CLI adapter and call the existing operation. |
| **Liskov substitution.** Does every implementation preserve the observable promises clients rely on, including failures? | A fake cancellation callback resolves on rejection while the real callback reports an error. Give both the same outcome contract and test that the dialog retains its error state. | An in-memory repository accepts stale saves while persistence rejects them. Exercise the same stale-save expectation against both. |
| **Interface segregation.** Does the client receive only the capabilities it uses? | A list screen needs read data but receives a client that also exposes cancellation and unrelated mutations. Pass a read function or the data the list renders. | `ListOrders` takes the entire aggregate writer to read a projection. Give it the narrower `OrderListQuery` capability. |
| **Dependency inversion.** Who owns the contract, and does it express the caller's policy or a tool's API? | Dialog behavior depends on an HTTP response and a cache client. Pass a cancellation callback with feature outcomes and let the feature wire the API and cache update. | Cancellation imports a database SDK and catches its stale-write exception. Let the application define the repository outcome and map the database exception in the adapter. |

Use ordinary functions and data for simple callers. Introduce a port where the
operation needs an outside capability or a contract that supports independent
drivers or implementations. A component's prop type or a function signature
can already express that contract.
