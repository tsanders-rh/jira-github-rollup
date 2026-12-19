"""Read-only adapters over Jira and GitHub.

Neither module in this package contains a code path that writes. That is a
property of the code, tested directly, and it is deliberately not delegated to
credential scope: development runs under whatever token is already on the
machine, and no such token is known to be permission-restricted.
"""
