# Copyright (c) 2026, Greycube Technologies and contributors
# For license information, please see license.txt
"""Which Tally voucher types become Sales / Purchase Invoices.

The lists are typed on the migration document ("Voucher Type Mapping"), so a company
whose Tally uses new voucher types needs no code change.  Only Tally's own standard
types live in code.  Pure functions - no ``frappe`` import.
"""
import csv
import io
from collections import defaultdict

from .branch_utils import norm

# Tally's built-in types.
STANDARD_SALES = ("Sales", "Credit Note")
STANDARD_PURCHASE = ("Purchase", "Debit Note")

# Used only when a migration document has both fields empty (documents created before
# these fields existed), so they keep importing exactly as before.
LEGACY_SALES = (
	"GST SALES", "SLEEP STUDY", "Rental Income", "NORMAL SLEEP STUDY", "ADVANCED SLEEP STUDY",
	"Normal Sleep Study - KA", "Consulting Fee", "Machine Installation Charges",
)
LEGACY_PURCHASE = ("PURCHASE", "PURCHASE - 5%", "PURCHASE - 18%", "Purchase Assets", "PURCHASE 12%")


class TypeSet:
	"""A set of voucher-type names matched case/whitespace-insensitively (``in``)."""

	def __init__(self, names=()):
		self._names = {norm(n) for n in names if n and n.strip()}

	def __contains__(self, name):
		return norm(name) in self._names

	def __len__(self):
		return len(self._names)


def parse_types(text):
	"""One voucher-type name per line; blank lines and ``#`` comments are ignored."""
	out = []
	for line in (text or "").splitlines():
		line = line.strip()
		if line and not line.startswith("#"):
			out.append(line)
	return out


def voucher_type_sets(sales_text, purchase_text):
	"""(sales TypeSet, purchase TypeSet): Tally's standard types plus the typed lists."""
	sales, purchase = parse_types(sales_text), parse_types(purchase_text)
	if not sales and not purchase:
		sales, purchase = list(LEGACY_SALES), list(LEGACY_PURCHASE)
	return TypeSet(STANDARD_SALES + tuple(sales)), TypeSet(STANDARD_PURCHASE + tuple(purchase))


class VoucherTypeStats:
	"""Every voucher type seen in the day book, where it was routed, and whether it
	carries stock lines.  A type with stock lines that lands in Journal Entry is the
	warning sign: a new sales/purchase type that nobody listed."""

	def __init__(self):
		self.rows = defaultdict(lambda: {"vouchers": 0, "with_stock": 0, "stock_as_je": 0,
		                                 "dest": defaultdict(int)})

	def add(self, voucher_type, destination, has_stock_lines):
		row = self.rows[voucher_type]
		row["vouchers"] += 1
		row["with_stock"] += 1 if has_stock_lines else 0
		row["dest"][destination] += 1
		if has_stock_lines and destination == "Journal Entry":
			row["stock_as_je"] += 1

	def flagged(self):
		"""Types with at least one voucher that has stock lines yet was imported as a
		Journal Entry (judged per voucher, so a type is not flagged merely because its
		stock-less vouchers are journals)."""
		return sorted(t for t, r in self.rows.items() if r["stock_as_je"])

	def to_csv(self):
		buf = io.StringIO()
		w = csv.writer(buf)
		w.writerow(["voucher_type", "vouchers", "with_stock_lines", "imported_as", "check"])
		flagged = set(self.flagged())
		for vtype, r in sorted(self.rows.items(), key=lambda kv: -kv[1]["vouchers"]):
			dest = ", ".join(f"{d} ({n})" for d, n in sorted(r["dest"].items()))
			note = ("has stock lines but imported as Journal Entry - add it to Sales/Purchase "
			        "Voucher Types if it should be an invoice") if vtype in flagged else ""
			w.writerow([vtype, r["vouchers"], r["with_stock"], dest, note])
		return buf.getvalue()

