# Copyright (c) 2026, Greycube Technologies and contributors
# For license information, please see license.txt
"""Tally cost-centre -> ERPNext Branch helpers.

Pure functions (no ``frappe`` import) so they can be unit-tested against a day-book
XML without a site.  They work on BeautifulSoup tags, exactly like the importer.

Why this exists
---------------
Tally books branch / department split as *cost-centre allocations* on a voucher's
ledger lines (``COSTCENTREALLOCATIONS.LIST``).  The importer used to drop them and
post every row to the company's default cost centre, so branch-wise reports needed a
manual re-tagging pass after import.  These helpers read the allocations, map them
to a Branch (the ``Branch`` accounting dimension) and report which ledgers carry
allocations only partly - the usual cause of "branch total != Tally cost-centre
summary" differences (e.g. discount lines tagged, sales lines not).
"""
import csv
import io
from collections import defaultdict
from decimal import Decimal, InvalidOperation

LEDGER_ENTRY_TAGS = ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST")
INVENTORY_ENTRY_TAGS = (
	"INVENTORYENTRIES.LIST",
	"ALLINVENTORYENTRIES.LIST",
	"INVENTORYENTRIESIN.LIST",
	"INVENTORYENTRIESOUT.LIST",
	"INVENTORYALLOCATIONS.LIST",
)


def norm(name):
	"""Case/whitespace-insensitive key for matching Tally names."""
	return " ".join((name or "").split()).lower()


def _text(tag, name):
	node = tag.find(name)
	return node.string.strip() if node is not None and node.string else ""


def _amount(text):
	try:
		return Decimal((text or "").strip() or "0")
	except InvalidOperation:
		return Decimal(0)


def is_party_entry(entry):
	return _text(entry, "ISPARTYLEDGER") == "Yes"


def cost_centre_allocations(node):
	"""[(cost centre name, Decimal amount)] found anywhere under ``node``."""
	out = []
	for alloc in node.find_all("COSTCENTREALLOCATIONS.LIST"):
		name = _text(alloc, "NAME")
		if name:
			out.append((name, _amount(_text(alloc, "AMOUNT"))))
	return out


def ledger_entries(voucher):
	entries = []
	for tag in LEDGER_ENTRY_TAGS:
		entries.extend(voucher.find_all(tag))
	return entries


def inventory_entries(voucher):
	entries = []
	for tag in INVENTORY_ENTRY_TAGS:
		entries.extend(voucher.find_all(tag))
	return entries


def voucher_allocations(voucher):
	"""Allocations on the voucher's P&L-side lines: non-party ledger entries plus
	inventory lines.  Party (debtor/creditor) lines are skipped - their allocations
	mirror the whole bill and would swamp the income/expense tags."""
	allocs = []
	for entry in ledger_entries(voucher):
		if not is_party_entry(entry):
			allocs.extend(cost_centre_allocations(entry))
	for entry in inventory_entries(voucher):
		allocs.extend(cost_centre_allocations(entry))
	return allocs


class BranchMap:
	"""Cost-centre name -> Branch, plus the fallback branch for untagged lines."""

	def __init__(self, mapping=None, default=None):
		self.mapping = {norm(k): v for k, v in (mapping or {}).items()}
		self.default = default

	@classmethod
	def from_text(cls, text, default=None):
		"""Parse the migration's mapping text: one ``Tally cost centre = Branch`` per line.
		Blank lines and lines starting with ``#`` are ignored.  Cost centres that are not
		listed are tagged to ``default`` - they do not each need a Branch of their own."""
		mapping = {}
		for line in (text or "").splitlines():
			line = line.strip()
			if not line or line.startswith("#") or "=" not in line:
				continue
			cost_centre, _sep, branch = line.rpartition("=")
			cost_centre, branch = cost_centre.strip(), branch.strip()
			if cost_centre and branch:
				mapping[cost_centre] = branch
		return cls(mapping, (default or "").strip() or None)

	def branches(self):
		"""Every Branch name this map can return."""
		return set(self.mapping.values()) | ({self.default} if self.default else set())

	def __bool__(self):
		return bool(self.mapping or self.default)

	def for_allocations(self, allocs):
		"""Branch holding the largest absolute amount of ``allocs``; the default
		branch when nothing maps (untagged line, or a cost centre not in the map)."""
		totals = defaultdict(Decimal)
		for name, amount in allocs:
			branch = self.mapping.get(norm(name))
			if branch:
				totals[branch] += abs(amount)
		if totals:
			return max(totals.items(), key=lambda kv: (kv[1], kv[0]))[0]
		return self.default

	def for_entry(self, entry):
		return self.for_allocations(cost_centre_allocations(entry))

	def for_voucher(self, voucher):
		return self.for_allocations(voucher_allocations(voucher))

	def unmapped(self, allocs):
		"""Cost-centre names in ``allocs`` that no branch claims."""
		return sorted({n for n, _a in allocs if norm(n) not in self.mapping})


class CoverageStats:
	"""Per-ledger count of lines with / without a cost-centre allocation.

	A ledger that is tagged on some lines but not others (``mixed``) is the warning
	sign: Tally's cost-centre summary will then differ from any per-branch report
	built on the tags.
	"""

	def __init__(self):
		self.rows = defaultdict(lambda: {"tagged": 0, "untagged": 0,
		                                 "tagged_amt": Decimal(0), "untagged_amt": Decimal(0)})
		self.cost_centres = defaultdict(int)

	def _count(self, node):
		ledger = _text(node, "LEDGERNAME")
		if not ledger:
			return
		amount = abs(_amount(_text(node, "AMOUNT")))
		allocs = cost_centre_allocations(node)
		row = self.rows[ledger]
		if allocs:
			row["tagged"] += 1
			row["tagged_amt"] += amount
			for name, _a in allocs:
				self.cost_centres[name] += 1
		else:
			row["untagged"] += 1
			row["untagged_amt"] += amount

	def add(self, voucher):
		# Ledger lines (taxes, discounts, journal lines) ...
		for entry in ledger_entries(voucher):
			if not is_party_entry(entry):
				self._count(entry)
		# ... and the income/expense ledger of each stock line, which Tally nests as
		# ACCOUNTINGALLOCATIONS.LIST inside the inventory entry (this is where an
		# invoice's Sales / Purchase amount lives).
		for inv in inventory_entries(voucher):
			for acct in inv.find_all("ACCOUNTINGALLOCATIONS.LIST"):
				self._count(acct)

	def mixed(self):
		return {k: v for k, v in self.rows.items() if v["tagged"] and v["untagged"]}

	def to_csv(self):
		"""CSV: ledger, status, tagged/untagged line counts and amounts."""
		buf = io.StringIO()
		w = csv.writer(buf)
		w.writerow(["ledger", "status", "tagged_lines", "untagged_lines",
		            "tagged_amount", "untagged_amount"])
		for ledger, v in sorted(self.rows.items(), key=lambda kv: -kv[1]["untagged_amt"]):
			status = "MIXED" if v["tagged"] and v["untagged"] else (
				"tagged" if v["tagged"] else "untagged")
			w.writerow([ledger, status, v["tagged"], v["untagged"],
			            f'{v["tagged_amt"]:.2f}', f'{v["untagged_amt"]:.2f}'])
		return buf.getvalue()

	def summary(self):
		mixed = self.mixed()
		untagged_amt = sum((v["untagged_amt"] for v in mixed.values()), Decimal(0))
		return {
			"ledgers": len(self.rows),
			"mixed_ledgers": len(mixed),
			"mixed_untagged_amount": float(untagged_amt),
			"cost_centres": dict(self.cost_centres),
		}

