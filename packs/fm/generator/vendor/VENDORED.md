# Vendored files

| File | Source | Commit | SHA-256 |
|---|---|---|---|
| sla.py | service-desk-agent/mcp_servers/facility/sla.py | 2bc67ea | e4f9beccfdb4410e250f8e725a5f2c0b4225873f399331b3213cee3c229d23ff |

History:
- 2bc67ea (2026-12-03): optional `overrides` parameter on `is_business_day`, `add_business_hours`
  and `deadline` (contract calendar overrides, Annex B). Without it, results are identical
  to 619e22a (tested in the help desk). The generator does not pass overrides yet (generator sync).
- 619e22a: first vendored copy.
