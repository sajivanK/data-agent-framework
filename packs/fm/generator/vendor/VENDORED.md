# Vendored files

Copies of code from other projects. Never edit these files here: change the
original, then copy it again and update the checksum below.

| File | Source | Commit | SHA-256 |
|---|---|---|---|
| sla.py | service-desk-agent/mcp_servers/facility/sla.py | 619e22a | edf4c8637c34ca2b15584b0a23d6213eb725f45bdcb866f97414692753206433 |

The generator checks this checksum on start and refuses to run if the copy was
edited, because fm_sla_due must be calculated exactly like the live agent does.