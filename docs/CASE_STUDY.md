# PILOT: case study

**Task.** Move approved customers, orders and suppliers into applications that have no integration, without duplicates, silent
errors or writes that nobody approved.

**Built.** A durable workflow engine (Python, PostgreSQL), API and browser connectors, read-back verification, approvals bound to
exact values and documents, exception handling, an audit trail, and a small web interface. No AI is needed at run time.

## How it was tested

A separate AI context that saw only user-facing documents wrote the test cases ("blind" cases). They were frozen before the run.
The first result was kept as the headline whatever it showed.

**The first blind run found serious defects.** 567 of 769 cases ended as expected. A real tax number format was refused, some
names were refused, one value was cut short and reported as success, and four unshipped or cancelled orders were recorded as
fulfilled. Five false successes in all.

**They were fixed, and new blind cases were written.** 796 of 804 cases then ended as expected, with **0 false successes**,
0 duplicate writes and 0 approval bypasses.

## Missed targets

| Target (normal cases completed) | First run | New cases after fixes |
|---|---|---|
| Customer, 98% | 203/210: **missed** | 200/200: met |
| Orders, 95% | 110/110: met | 95/100: **missed** |
| Supplier with approval, 95% | 32/108: **missed** | 100/100: met |
| Supplier without approval, 95% | 29/108: **missed** | 100/100: met |

Targets are judged on the lower bound of a 95% confidence interval, which is why 95/100 misses 95%.

Also on record:

- A later order check scored 97/100 with three automatic false successes. The cause was two documents contradicting each other,
  not wrong data; the score and the missed target stand.
- The stricter shipment check then broke 24 older order cases. The status rule was corrected afterwards and re-tested on cases
  already seen, not on new blind cases.
- The first clean-install test run had two failures, fixed in the test harness.

## What these numbers do not show

PILOT was built and measured on sample business systems made for this project, so real systems will behave in ways these
do not. Approvals during testing were made by scripted accounts, so no person's judgement was measured. The same developer
built the product and ran the tests, and the blind authors were AI contexts: there has been no independent evaluation. It
ran on one machine, and is not certified or ready for production (no TLS, multi-factor sign-in or encryption at rest).
