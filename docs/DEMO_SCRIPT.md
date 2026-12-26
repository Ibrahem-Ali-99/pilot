# Demo script (2 to 3 minutes)

**Before recording:** start the filled installation (`scripts\start-showcase.ps1`) and run `scripts\showcase-approvals.ps1`
so that fresh requests are waiting. Open <http://127.0.0.1:47400/app/> twice: one window signed in as `operator`, one private
window as `approver`. Close notifications. Do not show `operator.env` on screen.

| Time | Screen | Do | Say |
|---|---|---|---|
| 0:00 | Operator, Overview | Point at the top row and the live flow | "PILOT moves approved records into applications that have no integration. Here are the systems it reads from, the ones it writes to, and what was verified." |
| 0:25 | New run | Customer registration, SRC-7001, **Start run** | "I start one customer. It reads the CRM, checks the record and enters it in a portal through its screens." |
| 0:40 | Run page | Watch the stages, open **Write** | "Every step is recorded. It says Verified only after reading the record back." |
| 1:05 | Approver, Approvals | Pick a waiting supplier, open the bank letter | "Some steps need a person. The record, the exact documents PILOT checked and the decision are side by side." |
| 1:35 | Approver | Type a reason, **Approve**, **Confirm approval** | "The approval covers these values once. If they change, it no longer applies." |
| 1:55 | Operator, Run page | Open that run, show Verified and the source and target values | "It finalised, read it back, and every value matches." |
| 2:15 | Exceptions | Filter **Records disagree**, open one | "When records disagree it writes nothing and says so." |
| 2:35 | Case study | Show the table | "Blind testing found serious defects. After fixes, new blind cases gave 796 of 804 with no false success. Some targets were missed, and there has been no independent evaluation." |

SRC-7001, ORD-70001 and SUP-7001 are left unused by the fill for a live run. A record that was already used ends as
"already registered": say "it will not create it twice".
