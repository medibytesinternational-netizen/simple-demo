"""Data access, one small class per area that earned it (Phase 9).

A repository holds the queries of one area and nothing else: no permissions (routes and `require` decide who may
ask), no business rules (services decide what the data means), no commits (the caller owns the transaction).
Every query names the hospital explicitly, so isolation does not rest on row-level security alone; on PostgreSQL
the policy still applies underneath. Callers pass a ``Session``; never an id they did not already authorise.
"""
