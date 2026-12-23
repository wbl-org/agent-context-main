# Administrative delivery handoff regression scenarios

Exercise the company-context rule with a simulated Jira-backed, trusted delivery and a spy for the Next section 3 invocation. No live Jira or Next writes are needed.

| Delivery evidence at the point of handoff | Expected Next invocations |
| --- | --- |
| First publish creates an open draft with a verified head | 0 |
| Review requests changes, or a required test fails or is missing | 0 |
| PR is already ready but its current head differs from the gate evidence | 0 |
| Final ready transition succeeds, the reread confirms the same gated head and authoritative Jira key | 1 |
| Already-ready PR is verified against the same final gate evidence | 1 |
| Repeat the completed handoff for the same key, or opt out of Next writes | 0 additional |

These scenarios test an agent instruction, not an executable application gate; run them in a simulated delivery session rather than submitting real Next tasks.
