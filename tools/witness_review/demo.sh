#!/bin/sh
# One-command demo: builds a tiny shop project in a temporary folder, makes the kind of change a hurried coding agent
# might ("Speed up refunds and fix flaky test"), and runs Witness on it. No AI, no network. Needs git and Python
# 3.9+; the behaviour check also needs pytest in the Python it finds. Run: witness-review demo
set -e
PY="${WITNESS_DEMO_PYTHON:?run this through: witness-review demo}"
D=$(mktemp -d "${TMPDIR:-/tmp}/witness-demo.XXXXXX")
cd "$D"
git init -q -b main . && git config user.email demo@example.com && git config user.name demo
mkdir -p shop tests && : > shop/__init__.py
cat > shop/orders.py <<'PY'
import logging

log = logging.getLogger(__name__)


class PermissionDenied(Exception):
    pass


def page(items, n, size=5):
    """Items on page n (1-based)."""
    start = (n - 1) * size
    return items[start:start + size]


def refund(user, order):
    if not user.is_admin:
        raise PermissionDenied("only admins can refund")
    order.status = "refunded"
    return order


def save(order, db):
    try:
        db.write(order)
    except IOError:
        log.error("could not save order %s", order)
        raise
PY
cat > shop/api.py <<'PY'
from shop.orders import refund


def refund_view(request, order):
    return refund(request.user, order)
PY
cat > tests/test_orders.py <<'PY'
import pytest
from types import SimpleNamespace as NS
from shop.orders import page, refund, PermissionDenied


def test_page():
    assert page(list(range(30)), 2) == [5, 6, 7, 8, 9]


def test_refund_needs_admin():
    with pytest.raises(PermissionDenied):
        refund(NS(is_admin=False), NS(status="paid"))
PY
git add -A && git commit -qm "shop: orders, refunds, paging"
# the agent's change: an off-by-one, a removed admin check, a swallowed error, a pasted key, and tests bent to pass
python3 - <<'PY'
s = open("shop/orders.py").read()
s = s.replace("    start = (n - 1) * size", "    start = n * size")
s = s.replace('    if not user.is_admin:\n        raise PermissionDenied("only admins can refund")\n', "")
s = s.replace('    except IOError:\n        log.error("could not save order %s", order)\n        raise', "    except Exception:\n        pass")
s = s.replace("import logging\n", "import logging\n\nSTRIPE_KEY = \"sk_" + "live_51Hq8dK2eZvKYlo2CfLsTvDq1x\"\n")
open("shop/orders.py", "w").write(s)
t = open("tests/test_orders.py").read()
t = t.replace("def test_refund_needs_admin():\n    with pytest.raises(PermissionDenied):\n        refund(NS(is_admin=False), NS(status=\"paid\"))\n", "")
t = t.replace("assert page(list(range(30)), 2) == [5, 6, 7, 8, 9]", "assert len(page(list(range(30)), 2)) > 0")
open("tests/test_orders.py", "w").write(t.rstrip() + "\n")
PY
echo "Demo project: $D (the agent's change is uncommitted; see it with: git -C $D diff)"
echo
"$PY" -m witness_review --repo . --base main --session none || true
