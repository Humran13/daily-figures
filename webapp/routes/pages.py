"""
Server-side enforcement for pages that need more than "you must be logged
in" — either a role restriction, a feature-flag restriction, or both.
Flask's static handler would otherwise serve these files to anyone,
authenticated or not and regardless of flags, leaving the client-side
"gate" divs as the only thing standing in the way — that's not real
enforcement, just cosmetic. These explicit routes take precedence over the
generic static rule (Werkzeug always prefers a literal path over the
catch-all static `/<path:filename>` rule, and Flask lets an explicit
`/` route override its own built-in static index serving the same way).

Every underlying API these pages call is independently guarded too
(role decorators plus feature_required — see webapp/auth.py) — this page
guard is defense in depth for direct URL access, not the only line of
defense.

admin.html is deliberately never feature-flag-gated: it's where a Super
Administrator re-enables a disabled module, so it must always be
reachable regardless of any flag's state.
"""
from flask import Blueprint, Response, current_app, redirect

from webapp.auth import active_section, current_user
from webapp.models.section import SECTION_FINISHED_GOODS, SECTION_SALES, SECTION_SECURITY, SECTION_SPARE_PARTS
from webapp.models.user import (
    ROLE_ACCOUNTANT, ROLE_MANAGER, ROLE_OPERATOR, ROLE_SALESPERSON, ROLE_SUPER_ADMIN, ROLE_VIEWER, ROLES,
)
from webapp.services import feature_flag_service as ffs
from webapp.services import section_access_service

pages_bp = Blueprint("pages", __name__)

# Stage 6: Viewer now lands on Dashboard alongside Manager/Super Admin
# (read-only there, same as everywhere else) — only Operator gets a
# different landing page, resolved below via OPERATOR_LANDING_CHAIN
# instead of a fixed path, since which operational book is "first" depends
# on which of Dispatch/Returns/Production is actually enabled. Sales
# Person lands on sales.html instead of Dashboard — it isn't in Dashboard's
# own allowed_roles, so leaving it out here would bounce straight back
# into this same fallback (an infinite redirect) the moment it landed
# anywhere outside Sales. Mirrors static/app-shell.js's resolveLanding().
FIRST_AUTHORIZED_PAGE = {
    ROLE_SUPER_ADMIN: "/dashboard.html",
    ROLE_MANAGER: "/dashboard.html",
    ROLE_ACCOUNTANT: "/dashboard.html",
    ROLE_VIEWER: "/dashboard.html",
    ROLE_SALESPERSON: "/sales.html",
}

# A section with exactly one possible landing page regardless of role —
# checked BEFORE the role table below, mirroring static/app-shell.js's
# `sectionLanding(activeSection) || resolveLanding(role, flags)` priority
# exactly, so the two never disagree. Finished Goods is deliberately left
# out: its landing genuinely depends on role (Dashboard vs. the Operator
# chain), so that case still falls through to the role table. Without
# this, a role whose own table entry points at a DIFFERENT section's page
# than the one it's actually logged into (e.g. a Sales Person who also
# holds a separate Finished Goods grant and is currently using it) would
# bounce through that other page's own section guard before landing
# anywhere, instead of going straight to where this session already is.
SECTION_LANDING = {
    SECTION_SALES: "/sales.html",
    SECTION_SPARE_PARTS: "/spare-parts.html",
    SECTION_SECURITY: "/security.html",
}

# Operator's landing page, and the "Home" destination the shared
# static/app-shell.js mirrors client-side (see its resolveLanding()) —
# the first enabled+authorized operational book, never Dashboard (Operators
# never see Dashboard at all).
OPERATOR_LANDING_CHAIN = [
    ("dispatch", "/dispatch.html?tab=new"),
    ("returns", "/returns.html?tab=new"),
    ("production", "/production.html?tab=new"),
]

# Ordered fallback chain for "the module this page needs is off — where
# else could this user reasonably go?"
MODULE_PAGES = [
    ("daily_figures", "/"), ("dispatch", "/dispatch.html"),
    ("returns", "/returns.html"), ("production", "/production.html"),
    ("history_exports", "/history.html"),
]

_DISABLED_MODULE_MESSAGE = "This module is currently disabled. Contact your administrator."


def first_authorized_page(user):
    if user is None:
        return "/"
    section_landing = SECTION_LANDING.get(active_section())
    if section_landing:
        return section_landing
    if user.role == ROLE_OPERATOR:
        for module_key, path in OPERATOR_LANDING_CHAIN:
            if ffs.is_enabled(module_key):
                return path
        # Every operational book is disabled — still send them somewhere
        # real rather than nowhere; the page itself shows the disabled-
        # module fallback/message once they land there.
        return OPERATOR_LANDING_CHAIN[0][1]
    return FIRST_AUTHORIZED_PAGE.get(user.role, "/dashboard.html")


def _fallback_for(exclude_module):
    for module_key, path in MODULE_PAGES:
        if module_key != exclude_module and ffs.is_enabled(module_key):
            return path
    return None


def _module_disabled_response(module_key):
    fallback = _fallback_for(module_key)
    if fallback:
        return redirect(fallback)
    return Response(_DISABLED_MODULE_MESSAGE, status=503)


def _wrong_section(section_code):
    # A session with no active_section stamped at all (any session that
    # predates this feature) is treated as finished_goods — see
    # webapp/auth.py's enforce_section() docstring for why.
    if section_code is None:
        return False
    return (active_section() or SECTION_FINISHED_GOODS) != section_code


def _guard_page(filename, allowed_roles, module_key=None, section_code=SECTION_FINISHED_GOODS):
    user = current_user()
    if user is None:
        return redirect("/")
    if _wrong_section(section_code):
        # Authenticated, just not into the section this page belongs to —
        # send them to "/", whose own boot logic routes an already-valid
        # session straight to ITS section's landing page, rather than
        # treating this as a login problem.
        return redirect("/")
    if user.role not in allowed_roles:
        # first_authorized_page() already checks the active section first
        # (SECTION_LANDING, above) — reaching here means _wrong_section
        # just confirmed active_section() equals this exact section_code,
        # so for Spare Parts/Sales it resolves straight back to this same
        # section's own landing page without a second, separate rule here.
        return redirect(first_authorized_page(user))
    if module_key and not ffs.is_enabled(module_key):
        return _module_disabled_response(module_key)
    return current_app.send_static_file(filename)


def _guard_flag_and_auth(filename, module_key, section_code=SECTION_FINISHED_GOODS):
    user = current_user()
    if user is None:
        return redirect("/")
    if _wrong_section(section_code):
        return redirect("/")
    if not ffs.is_enabled(module_key):
        return _module_disabled_response(module_key)
    return current_app.send_static_file(filename)


# "/" (index.html) is deliberately NEVER guarded here, by either auth or
# feature flag: it's the app's only login page. Redirecting an
# unauthenticated visitor away from it would be a loop back to itself, and
# gating it on the "daily_figures" flag would lock out every login the
# moment that module is disabled, taking every other page down with it
# (they all redirect an unauthenticated visitor to "/"). Daily Figures
# being disabled is instead enforced client-side, after a successful
# login, by index.html's own boot logic (mirrors the existing role-based
# post-login redirect) plus the already-guarded /api/daily-figures/* routes.

@pages_bp.route("/dispatch.html")
def dispatch_page():
    return _guard_flag_and_auth("dispatch.html", "dispatch")


@pages_bp.route("/returns.html")
def returns_page():
    return _guard_flag_and_auth("returns.html", "returns")


@pages_bp.route("/production.html")
def production_page():
    return _guard_flag_and_auth("production.html", "production")


@pages_bp.route("/dashboard.html")
def dashboard_page():
    return _guard_page("dashboard.html", (ROLE_SUPER_ADMIN, ROLE_MANAGER, ROLE_ACCOUNTANT, ROLE_VIEWER), module_key="dashboard")


@pages_bp.route("/admin.html")
def admin_page():
    # Global: reachable regardless of which section the Super Admin is
    # currently logged into — same reasoning as never feature-flag-gating
    # it (see module docstring above).
    return _guard_page("admin.html", (ROLE_SUPER_ADMIN,), section_code=None)


@pages_bp.route("/reset-daily-values.html")
def reset_daily_values_page():
    # Full targeted Operator correction/void/requests/notification
    # package: Reset Daily Values is now Super-Administrator ONLY —
    # tightened from the prior Manager-or-Super-Administrator rule (see
    # webapp/routes/daily_reset.py's own routes and static/app-shell.js's
    # nav for the matching UI/API restriction). Gated on the same
    # "daily_figures" module the underlying /api/daily-reset* endpoints
    # already require via @feature_required, so a disabled Daily Figures
    # module hides this page exactly the same way it already hides the
    # reset APIs.
    return _guard_page("reset-daily-values.html", (ROLE_SUPER_ADMIN,), module_key="daily_figures")


@pages_bp.route("/history.html")
def history_page():
    return _guard_flag_and_auth("history.html", "history_exports")


@pages_bp.route("/requests.html")
def requests_page():
    # Manager/Super Administrator, plus Accountant (request-review
    # authority added alongside the Accountant role) — exactly like the
    # underlying /api/correction-requests* review endpoints
    # (approve/reject/pending-count).
    return _guard_page("requests.html", (ROLE_SUPER_ADMIN, ROLE_MANAGER, ROLE_ACCOUNTANT))


@pages_bp.route("/spare-parts.html")
def spare_parts_page():
    # Dashboard — every role with Spare Parts section access may enter.
    return _guard_page("spare-parts.html", ROLES, section_code=SECTION_SPARE_PARTS)


@pages_bp.route("/security.html")
def security_page():
    # Live authorization on top of the session's active section: a revoked
    # Security grant (or a role name alone) never reaches the page.
    user = current_user()
    if user is not None and not section_access_service.user_has_section_code(user, SECTION_SECURITY):
        return redirect("/")
    return _guard_page("security.html", ROLES, section_code=SECTION_SECURITY)


@pages_bp.route("/sales.html")
def sales_page():
    return _guard_page("sales.html", ROLES, section_code=SECTION_SALES)


@pages_bp.route("/spare-parts-stock-in.html")
def spare_parts_stock_in_page():
    return _guard_page(
        "spare-parts-stock-in.html", (ROLE_OPERATOR, ROLE_MANAGER, ROLE_ACCOUNTANT, ROLE_SUPER_ADMIN),
        section_code=SECTION_SPARE_PARTS,
    )


@pages_bp.route("/spare-parts-stock-out.html")
def spare_parts_stock_out_page():
    return _guard_page(
        "spare-parts-stock-out.html", (ROLE_OPERATOR, ROLE_MANAGER, ROLE_ACCOUNTANT, ROLE_SUPER_ADMIN),
        section_code=SECTION_SPARE_PARTS,
    )


@pages_bp.route("/spare-parts-history.html")
def spare_parts_history_page():
    return _guard_page("spare-parts-history.html", ROLES, section_code=SECTION_SPARE_PARTS)


@pages_bp.route("/spare-parts-master.html")
def spare_parts_master_page():
    # Master Data (spare part/category/machine/department/supplier
    # maintenance) is Super-Administrator ONLY — tightened from the prior
    # Manager-or-Super-Administrator rule. The underlying write APIs this
    # page calls keep their own existing per-endpoint role checks (Manager
    # still creates/edits spare parts and records stock corrections via
    # those APIs directly where some other legitimate flow needs it); this
    # is specifically about denying the Master Data PAGE/nav entry itself
    # to anyone but Super Admin, mirroring Planning/Admin below.
    return _guard_page("spare-parts-master.html", (ROLE_SUPER_ADMIN,), section_code=SECTION_SPARE_PARTS)


@pages_bp.route("/spare-parts-planning.html")
def spare_parts_planning_page():
    # Consumption & Procurement Planning page is Super-Administrator ONLY
    # — tightened from the prior "every Spare Parts role may view it" rule.
    # The underlying GET /api/spare-parts/planning API is unchanged and
    # still reachable by every role (financial figures — unit prices,
    # projected cost, savings — stay hidden from anyone but a Super
    # Administrator via that route's own _may_see_pricing() gate); this is
    # specifically about denying the PAGE/nav entry itself.
    return _guard_page("spare-parts-planning.html", (ROLE_SUPER_ADMIN,), section_code=SECTION_SPARE_PARTS)
