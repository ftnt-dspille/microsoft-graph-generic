"""Which mocks were not captured live, and why.

Every success mock lives in fixtures/live/ (captured from a FortiSOAR box running this connector
against a lab tenant) unless it is listed in SYNTHETIC_OPS, in which case it lives in
fixtures/synthetic/ and is shaped from the connector's own return path. A synthetic mock says so
in its ``source`` field; the coverage test keeps the two in step.
"""
from __future__ import annotations

#: operation -> why its success mock is synthetic
SYNTHETIC_OPS: dict[str, str] = {
    "complete_device_login": "needs a person to sign in at the device page; the live path stops at "
                             "'authorization pending' and the success shape is taken from _login_result",
    "complete_auth_login": "needs a person to sign in through the browser and paste the redirect URL; "
                           "the success shape is taken from _login_result",
}

#: HTTP status -> why its error mock is synthetic (absent entries were captured live)
SYNTHETIC_STATUS: dict[str, str] = {
    "429": "Graph throttling cannot be provoked on demand against the lab tenant; the shape follows the "
           "Graph throttling documentation (Retry-After header, 429 TooManyRequests)",
}
