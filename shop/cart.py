"""Session-based shopping cart for the store.

No account is needed to buy — the cart lives in the visitor's session as
``{product_id: {"quantity": n}}`` and is resolved against live ``Product``
rows on every read, so price and stock changes and deletions are always
reflected without a stale snapshot.
"""
from decimal import Decimal

from .models import Product

SESSION_KEY = "shop_cart"


class Cart:
    def __init__(self, request):
        # SessionMiddleware is always present through the real app, but a
        # bare RequestFactory request has no session — fall back to an empty,
        # unsaved cart rather than error out.
        self.session = getattr(request, "session", None)
        cart = self.session.get(SESSION_KEY) if self.session is not None else None
        if not isinstance(cart, dict):
            cart = {}
            if self.session is not None:
                self.session[SESSION_KEY] = cart
        self.cart = cart
        self._lines = None

    def _save(self):
        self._lines = None
        if self.session is None:
            return
        self.session[SESSION_KEY] = self.cart
        self.session.modified = True

    def add(self, product, quantity=1):
        pid = str(product.pk)
        current = self.cart.get(pid, {}).get("quantity", 0)
        new_quantity = max(1, current + quantity)
        if product.stock:
            new_quantity = min(new_quantity, product.stock)
        self.cart[pid] = {"quantity": new_quantity}
        self._save()

    def set_quantity(self, product, quantity):
        pid = str(product.pk)
        if quantity <= 0:
            self.remove(product)
            return
        if product.stock:
            quantity = min(quantity, product.stock)
        self.cart[pid] = {"quantity": quantity}
        self._save()

    def remove(self, product):
        pid = str(product.pk)
        if pid in self.cart:
            del self.cart[pid]
            self._save()

    def clear(self):
        self.cart = {}
        self._save()

    def lines(self):
        """Each line with its *requested* quantity — not clamped to the
        product's current stock. Stock may have dropped since the item was
        added (someone else bought the last copies); checkout re-validates
        against live stock and reports the shortfall rather than silently
        shrinking the order."""
        if self._lines is None:
            # Only numeric keys: the session is ours, but never trust it blindly.
            ids = [pid for pid in self.cart if isinstance(pid, str) and pid.isdigit()]
            products = (Product.objects.filter(pk__in=ids, is_active=True)
                        .prefetch_related("images"))
            by_id = {str(p.pk): p for p in products}
            lines = []
            for pid, entry in self.cart.items():
                product = by_id.get(pid)
                quantity = entry.get("quantity", 0) if isinstance(entry, dict) else 0
                if not product or not isinstance(quantity, int) or quantity <= 0:
                    continue
                lines.append({
                    "product": product,
                    "quantity": quantity,
                    "unit_price": product.price,
                    "line_total": product.price * quantity,
                })
            self._lines = lines
        return self._lines

    def __iter__(self):
        return iter(self.lines())

    def __len__(self):
        return sum(item["quantity"] for item in self.lines())

    @property
    def subtotal(self):
        return sum((item["line_total"] for item in self.lines()), Decimal("0"))
