# Bug Fixing Source Hierarchy

## Source priority

Apply the user's current instruction hierarchy. For bug-specific evidence, use this order within that hierarchy:

1. current repository instructions and documentation applicable to the changed path;
2. current source code, tests, configuration, schemas, contracts, migrations, and relevant history in the verified workspace;
3. current issue, pull-request, CI, runtime, log, screenshot, or reproduction evidence from authorized sources;
4. current company knowledge when the defect depends on internal product or operational behavior;
5. current official or primary public sources when an external framework, dependency, protocol, platform, or standard fact materially affects the diagnosis.

Repository implementation describes current behavior but does not override explicit requirements. When sources conflict, state the conflict, compare scope and freshness, and follow the highest-priority current source rather than merging incompatible rules.

Never send proprietary code, private URLs, internal issue content, branch names, logs, screenshots, customer data, or credentials to public search.
