"""The public example portfolio: one account anyone may look at and nobody may change.

There is no password to publish. A visitor asks `/api/auth/demo/` for an access
token and gets one for the demo user and no other. Everything that keeps the
demo harmless is decided here, from the user the token names:

* the setting is off by default, and turning it off ends live demo sessions on
  their next request, not when their token runs out;
* only the reads listed below are answered. A new endpoint is closed to the demo
  until someone adds it here, which is the safe way to forget;
* the address is a constant, not a setting, so no typo in an environment file
  can open a real member's portfolio. It ends in `.invalid`, which can receive
  no mail, so nobody can confirm it through sign-up.
"""
from django.conf import settings
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from .models import User

DEMO_EMAIL = "demo@example.invalid"
READ_ONLY = "This is an example portfolio, so nothing in it can be changed."

# Named routes the portfolio, activity, research and compare pages read. Left
# out on purpose: the data export, the solver behind "my optimal" (its GET
# queues a job), and every admin route.
READS = frozenset({
    "me",
    "asset-list", "asset-catalog",
    "account-list", "account-detail", "holding-list", "holding-detail",
    "liability-list", "liability-detail",
    "ledger-index", "ledger-list", "ledger-position", "transaction-list",
    "account-performance", "account-data-quality", "account-valuation",
    "watchlist", "corporate-action-list",
    "valuation", "snapshot-list", "performance", "insights", "integrity",
    "prices-latest", "prices-history",
    "analytics", "analytics-benchmarks", "assets-returns", "comparison", "guidance",
    "explore-stock-search", "explore-stock-dossier", "explore-stock-evidence",
    "research-settings", "research-runs", "research-run-detail",
})


def is_demo(user) -> bool:
    return getattr(user, "email", None) == DEMO_EMAIL


def demo_user():
    """The user a visitor may look at, or None while the demo is not available.

    `seed_showcase --public-demo` makes it without a usable password. A real
    member always has one, so a row that has one is not ours to open.
    """
    if not settings.DEMO_ENABLED:
        return None
    user = User.objects.filter(email=DEMO_EMAIL, is_active=True, role=User.Role.USER).first()
    if user is None or user.has_usable_password() or not user.accounts.exists():
        return None
    return user


def check_request(request) -> None:
    """Raise unless this request, made as the demo user, is one of the reads above."""
    if not settings.DEMO_ENABLED:
        raise AuthenticationFailed("The example portfolio is not available.")
    match = getattr(request, "resolver_match", None)
    if request.method not in ("GET", "HEAD", "OPTIONS") or match is None or match.url_name not in READS:
        raise PermissionDenied({"detail": READ_ONLY, "reason": "demo_read_only"})
