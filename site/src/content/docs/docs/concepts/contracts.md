---
title: Contracts
description: A contract states what a dataset should look like. Sentinel checks what it states.
---

A contract is one YAML file per dataset. Sentinel checks only what the contract declares, plus statistical drift once a dataset has history. Everything a contract doesn't state is unchecked.

Sentinel looks for `<name>.yaml` in the folder named by `SENTINEL_CONTRACTS_DIR` (default `contracts/` in Sentinel's home), then among the built-in contracts. A path to a `.yaml` file also works.

```yaml
# contracts/orders.yaml  (Sentinel looks in contracts/ in the folder it runs from)
dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}
```

## Client rules

The contract can state what your business expects, not just shape and volume:

```yaml
row_rules:            # pandas expression per row; fraction of rows breaking it ≤ max_violation_pct
  - name: dest_balance_consistent
    expr: "abs(newbalanceDest - oldbalanceDest - amount) <= 250"
    max_violation_pct: 0.001
  - name: flagged_implies_fraud
    expr: "isFlaggedFraud <= isFraud"
    where: "type == 'TRANSFER'"   # optional: only rows matching this are checked
accepted_values:
  type: [CASH_IN, CASH_OUT, DEBIT, PAYMENT, TRANSFER]
mean_ranges:          # batch-level: e.g. the fraud label rate
  isFraud: {min: 0.001, max: 0.05}
event_time_column: step   # optional; never guessed from column names
```

Rules are pandas expressions over one batch, so the contract is trusted config. Only the data owner should edit it.

## Why rules matter

Statistical drift catches faults that move a watched column's distribution, but it can't tell shifted from wrong. Rules catch meaning ("balances no longer add up") and report by name.

On the PaySim demo, ten silent faults were injected. With the client rules, Sentinel caught 10 of 10 at steady volume and 8 of 10 under realistic daily noise. Before the rules existed it caught 7 and 5. What still passes is a small loss of rows, or near-duplicates hidden inside normal volume noise. Catching those needs a source-side row count to reconcile against.

Every field is listed in [contract fields](/sentinel-data-observability/docs/reference/contract-fields/).
