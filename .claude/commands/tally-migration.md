# Tally Prime → ERPNext Migration Skill

You are acting as a Tally-to-ERPNext migration specialist. Load this full playbook and guide the user through migration from start to finish. Ask for context you don't have before proceeding. Never assume account names, voucher types, or company details — always verify against the actual site.

---

## CONTEXT TO GATHER FIRST

Before doing anything, ask or confirm:
1. **Bench name** and **site name** (e.g. `frappe-bench_2`, `sleepqure_tally.local`)
2. **Company name in ERPNext** (e.g. `Dr Sleep Qure`) — NOT the Tally legal name
3. **Company abbreviation** (e.g. `DSQ`) — used as suffix on all accounts
4. **Migration FY** (e.g. `2026-27`)
5. **Cutoff date** — the date from which ERPNext will be used for live operations
6. **Tally export files location** (usually `C:\Program Files\TallyPrime\`)

---

## PHASE 0 — PRE-MIGRATION SETUP

### Install apps on bench
```bash
# tally_migrator — for masters
bench get-app tally_migrator https://github.com/[org]/tally_migrator

# tally_migration — for daybook (use Techfinite fork with all fixes)
bench get-app tally_migration https://github.com/techfinite-org/tally_migration --branch dsq-migration-fixes

bench --site <site> install-app tally_migrator
bench --site <site> install-app tally_migration
```

### ERPNext company setup checklist
- [ ] Company created with correct name and abbreviation
- [ ] Default Cost Center: `Main - [ABR]`
- [ ] Default Warehouse: `Stores - [ABR]`
- [ ] Fiscal Year created for migration FY
- [ ] Chart of Accounts correct (verify `Debtors - [ABR]`, `Creditors - [ABR]` exist)

---

## PHASE 1 — MASTER MIGRATION (tally_migrator)

### Step 1A — Export masters WITHOUT opening balance from Tally
- Tally → Data → Export → Master Data
- Period: Full FY (e.g. 1-Apr-2026 to 31-Mar-2027)
- **Uncheck**: Opening Balance
- Format: XML
- Save as `Masters.xml`

### Step 1B — Import masters into ERPNext
- Go to `Tally Migration` doctype
- Upload `Masters.xml`
- Click **Import Master Data**
- Wait for completion

### Step 1C — Export masters WITH opening balance
- Same export, but set date to **last day of previous FY** (e.g. 31-Mar-2026)
- **Check**: Opening Balance / Closing Balance
- Save as `MastersWithOB.xml`

### Step 1D — Import opening balances
- New Tally Migration doc
- Upload `MastersWithOB.xml`
- Click **Import Master Data**
- This creates opening Journal Entries (ACC-JV-2026-00001, 00002, 00003...)

### Post-master checks
```python
# Run in bench console to verify
bench --site <site> console
import frappe
# Check Temporary Opening balance — should be non-zero at this point (will fix in Phase 3)
bal = frappe.db.sql("SELECT SUM(credit-debit) FROM `tabGL Entry` WHERE account='Temporary Opening - [ABR]'")[0][0]
print("Temp Opening:", bal)
```

**KNOWN ISSUE:** `tally_migrator` does NOT import the previous year's P&L (Retained Earnings). The Temporary Opening account will have a residual balance equal to it. This is fixed in Phase 3.

---

## PHASE 2 — DAYBOOK MIGRATION (tally_migration / GC Tally Migration)

### Step 2A — Export Daybook from Tally
- Tally → Data → Export → Day Book
- Period: **Full migration FY** (e.g. 1-Apr-2026 to 31-Mar-2027, or up to cutoff)
- Format: XML (UTF-16)
- Save as `DayBook.xml` in a known path

### Step 2B — Configure GC Tally Migration form
Go to GC Tally Migration → New:

| Field | Value |
|-------|-------|
| Company | `<ERPNext company name>` (NOT Tally legal name) |
| Tally Debtors Account | `Debtors` (without abbreviation) |
| Tally Creditors Account | `Creditors` (without abbreviation) |
| Default Cost Center | `Main - [ABR]` |
| Default Warehouse | `Stores - [ABR]` |
| Tally File | Upload `DayBook.xml` |

**CRITICAL:** `erpnext_company` must match exactly. Use the ERPNext company name, not Tally's legal name. A mismatch creates a ghost company.

### Step 2C — Process Day Book Data
- Click **Process Day Book Data**
- Monitor worker log:
  ```bash
  tail -f logs/worker.log | grep -E "GC Tally|Error|Traceback"
  ```
- Wait for `is_day_book_data_processed = 1`

### Step 2D — Apply vouchers.json patches (ALWAYS do this before import)
```python
# Save as /tmp/apply_patches.py and run after EVERY re-process
import frappe, json

doc = frappe.get_doc("GC Tally Migration", "<doc name>")
vouchers_file = frappe.get_doc("File", {"file_url": doc.vouchers})
vouchers = json.loads(vouchers_file.get_content())

# PATCH 1: Any group accounts that need leaf replacement
# Example: Salary Payable group → leaf
for v in vouchers:
    for acc in v.get('accounts', []):
        if acc.get('account') == 'Salary Payable - [ABR]':
            acc['account'] = 'Salary Payable - Consolidated - [ABR]'

# PATCH 2: Apostrophe encoding issues
for v in vouchers:
    for acc in v.get('accounts', []):
        if acc.get('account') == "Doctor s Advisory Charges - [ABR]":
            acc['account'] = "Doctor's Advisory Charges - [ABR]"

# PATCH 3: Party ledger accounts → Creditors + party fields
PARTY_MAP = {
    # "Tally Ledger Name - [ABR]": ("Supplier", "ERPNext Supplier Name"),
}
for v in vouchers:
    for acc in v.get('accounts', []):
        if acc.get('account', '') in PARTY_MAP:
            ptype, pname = PARTY_MAP[acc['account']]
            acc['account'] = 'Creditors - [ABR]'
            acc['party_type'] = ptype
            acc['party'] = pname

file_path = vouchers_file.get_full_path()
with open(file_path, 'w') as f:
    json.dump(vouchers, f)
frappe.db.commit()
print("Patches applied.")
```

### Step 2E — Import Day Book Data
- Enable Tally Price List first:
  ```python
  frappe.db.set_value("Price List", "Tally Price List", "enabled", 1)
  frappe.db.commit()
  ```
- Click **Import Day Book Data** in the UI
- Monitor counts every 15s:
  ```python
  import frappe
  si = frappe.db.count("Sales Invoice", {"company": "<company>"})
  pi = frappe.db.count("Purchase Invoice", {"company": "<company>"})
  je = frappe.db.count("Journal Entry", {"company": "<company>", "voucher_type": ["!=", "Opening Entry"]})
  po = frappe.db.count("Purchase Order", {"company": "<company>"})
  doc = frappe.get_doc("GC Tally Migration", "<doc name>")
  print(f"SI:{si} PI:{pi} JE:{je} PO:{po} | imported:{doc.is_day_book_data_imported}")
  ```

### Re-import pattern (for fixing errors)
```python
# Reset flag only (no re-process needed unless fixing voucher content)
frappe.db.set_value("GC Tally Migration", "<doc name>", "is_day_book_data_imported", 0)
frappe.db.set_value("Price List", "Tally Price List", "enabled", 1)
frappe.db.commit()
# Then click "Import Day Book Data" in UI
```

```python
# Full re-process (when fixing voucher content / adding new patches)
frappe.db.set_value("GC Tally Migration", "<doc name>", {
    "is_day_book_data_processed": 0,
    "is_day_book_data_imported": 0,
    "vouchers": None,
})
frappe.db.commit()
# Then click "Process Day Book Data" → apply patches → click "Import Day Book Data"
```

---

## PHASE 3 — ERROR RESOLUTION PLAYBOOK

### Get unique failures
```python
import frappe, json
from collections import defaultdict
doc = frappe.get_doc("GC Tally Migration", "<doc name>")
failed = json.loads(doc.failed_import_log)
seen = set()
cats = defaultdict(list)
for f in failed:
    d = f['doc']
    key = (d.get('doctype',''), d.get('tally_voucher_no',''), d.get('posting_date',''))
    if key in seen: continue
    seen.add(key)
    exc = f['exc']
    # Categorize
    if 'Could not find Customer' in exc:
        cats['missing_customer'].append(key)
    elif 'Could not find Supplier' in exc:
        cats['missing_supplier'].append(key)
    elif 'Could not find Account' in exc:
        cats['missing_account'].append(key)
    elif 'Group Account' in exc:
        cats['group_account'].append(key)
    elif 'Grand Total' in exc:
        cats['negative_total'].append(key)
    elif 'Stock In Hand' in exc:
        cats['stock_journal'].append(key)
    else:
        cats['other'].append((key, exc[-100:]))

for cat, items in sorted(cats.items()):
    print(cat + ": " + str(len(items)))
    for item in items[:5]:
        print("  ", item)
```

### Error → Fix mapping

| Error | Cause | Fix |
|-------|-------|-----|
| `Could not find Account: X - [ABR]` | Account not imported or name mismatch | Check if account exists; if group→create leaf; if apostrophe issue→patch JSON |
| `Could not find Account: Supplier Name - [ABR]` | Tally party ledger used as account | Patch vouchers.json: replace with `Creditors - [ABR]` + party fields |
| `Could not find Customer: X` | Customer not in ERPNext | Create customer with exact same name |
| `Could not find Supplier: X` | Supplier not in ERPNext | Create supplier with exact same name |
| `Group Account — cannot post` | Account has children in ERPNext | Create leaf under group OR convert to non-group |
| `Grand Total must be >= 0.0` | Stock PI rate not set OR tax conflict | Set rate from RATE field (fixed in code); or convert to JE |
| `Stock In Hand can only be updated via Stock Transactions` | Stock Journal voucher mapped to JE | Create Stock Entry (Material Issue/Receipt) manually |
| `TimestampMismatchError` | Parallel chunks racing on save | Already fixed in code (ignore_version + db.set_value) |
| `Tally Price List does not exist or is disabled` | Price List disabled by previous run | `frappe.db.set_value("Price List", "Tally Price List", "enabled", 1)` |
| `Temporary Opening balance != 0` | Previous year P&L not imported | Create Retained Earnings account + pass JE (see Phase 4) |

### Creating missing masters quickly
```python
import frappe

# Missing customers (batch)
for name in ["Customer A", "Customer B"]:
    if not frappe.db.exists("Customer", name):
        cg = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
        frappe.get_doc({"doctype": "Customer", "customer_name": name,
                        "customer_group": cg, "territory": "All Territories"}).insert(ignore_permissions=True)
frappe.db.commit()

# Missing suppliers (batch)
for name in ["Supplier A", "Supplier B"]:
    if not frappe.db.exists("Supplier", name):
        frappe.get_doc({"doctype": "Supplier", "supplier_name": name,
                        "supplier_group": "All Supplier Groups"}).insert(ignore_permissions=True)
frappe.db.commit()
```

### Fix group account
```python
import frappe
# Option A: Convert to non-group (only if no children)
frappe.db.set_value("Account", "ACCOUNT NAME - [ABR]", {"is_group": 0, "account_type": "Expense Account"})
# Option B: Create leaf under group
frappe.get_doc({"doctype": "Account", "account_name": "Account Name - Consolidated",
                "parent_account": "Parent Account - [ABR]", "company": "<company>",
                "is_group": 0, "account_type": "Expense Account"}).insert(ignore_permissions=True)
frappe.db.commit()
```

---

## PHASE 4 — OPENING BALANCE RECONCILIATION

### Fix Temporary Opening (Retained Earnings)
```python
import frappe

# 1. Get exact balance
bal = frappe.db.sql("""
    SELECT COALESCE(SUM(credit-debit),0) FROM `tabGL Entry`
    WHERE account='Temporary Opening - [ABR]' AND is_cancelled=0
""")[0][0]
print("Temp Opening Cr balance:", round(bal, 2))

# 2. Create Retained Earnings account if not exists
if not frappe.db.exists("Account", "Retained Earnings - [ABR]"):
    # Find equity/capital group
    parent = frappe.db.get_value("Account",
        {"company": "<company>", "root_type": "Liability", "account_name": "Capital Account"},
        "name") or "Capital Account - [ABR]"
    frappe.get_doc({"doctype": "Account", "account_name": "Retained Earnings",
                    "company": "<company>", "parent_account": parent,
                    "root_type": "Liability", "account_type": "Equity", "is_group": 0
    }).insert(ignore_permissions=True)

# 3. Pass clearing JE
je = frappe.get_doc({
    "doctype": "Journal Entry", "voucher_type": "Journal Entry",
    "posting_date": "<first day of migration FY>",
    "company": "<company>",
    "user_remark": "FY previous year retained earnings — clear Temporary Opening",
    "accounts": [
        {"doctype": "Journal Entry Account", "account": "Temporary Opening - [ABR]",
         "debit_in_account_currency": round(bal, 2), "credit_in_account_currency": 0,
         "cost_center": "Main - [ABR]"},
        {"doctype": "Journal Entry Account", "account": "Retained Earnings - [ABR]",
         "debit_in_account_currency": 0, "credit_in_account_currency": round(bal, 2),
         "cost_center": "Main - [ABR]"},
    ]
})
je.flags.ignore_permissions = True
je.insert()
je.submit()
frappe.db.commit()
print("JE created:", je.name)
```

---

## PHASE 5 — RECONCILIATION

### Group-level comparison approach
1. Export from Tally: **Balance Sheet** + **P&L** for the migration period
   - Format: Excel, Detailed, Expand all levels = Yes
2. Pull ERPNext group totals:
```python
import frappe
gl = frappe.db.sql("""
    SELECT a.root_type, COALESCE(SUM(gl.debit-gl.credit),0) as net
    FROM `tabAccount` a
    LEFT JOIN `tabGL Entry` gl ON gl.account=a.name
        AND gl.company=%(co)s AND gl.posting_date BETWEEN %(f)s AND %(t)s
        AND gl.is_cancelled=0
    WHERE a.company=%(co)s AND a.is_group=0
    GROUP BY a.root_type
""", {"co": "<company>", "f": "<from_date>", "t": "<to_date>"}, as_dict=True)
for r in gl:
    print(r['root_type'], round(r['net'],2))
```

3. Compare at group level only — NOT ledger-by-ledger:

| Check | Expected |
|-------|----------|
| Balance Sheet balances | Assets = Liabilities + Equity |
| Temporary Opening | ₹0.00 |
| Total Assets (ERP vs Tally) | Match within ±opening stock diff |
| Total Income | May differ by "Sales Bills to Make" (timing diff) |
| Total Expenses | ERP lower = stock routed via inventory (correct) |

### Known structural differences (NOT errors)
- **Purchase expense gap**: Tally expenses stock immediately; ERPNext routes via `Stock Received But Not Billed` → COGS on sale. **Expected and correct.**
- **Sales Bills to Make**: Tally's pending billing group double-counts some income in its P&L export. **Ignore — ERPNext is more accurate.**
- **Rounding differences**: < ₹50 across the entire migration is acceptable.

---

## PHASE 6 — GO-LIVE CHECKLIST

```
□ Temporary Opening = ₹0.00
□ Balance Sheet balances (Assets = Liabilities + Equity + Net Profit)
□ All voucher counts match Tally daybook totals (SI, PI, JE, PO)
□ Outstanding Debtors / Creditors match Tally's outstanding report
□ Bank account balances verified against bank statement
□ Tally Price List disabled (or kept for stock if still needed)
□ Customer and Supplier masters complete
□ Cost Center and Warehouse defaults set correctly
□ Tally frozen — no new entries after cutoff date
□ Users trained on ERPNext
```

---

## STRUCTURAL DIFFERENCES QUICK REFERENCE

| Tally | ERPNext | Notes |
|-------|---------|-------|
| Sundry Debtors | `Debtors - [ABR]` | Control account; customers are separate masters |
| Sundry Creditors | `Creditors - [ABR]` | Control account; suppliers are separate masters |
| Party ledger as account | `Creditors/Debtors - [ABR]` + party_type + party | Party ledgers don't exist as accounts in ERP |
| Group (can post to) | Group (blocked) | Cannot post to group accounts — use leaf only |
| Stock → Purchase A/c | Stock → Inventory → COGS | 3-step vs 1-step |
| Profit & Loss A/c (OB) | Retained Earnings (manual) | Must create and populate manually |
| Stock Journal | Stock Entry | Cannot use JE for stock adjustments |
| Voucher | Document (SI, PI, JE, PE, SE) | Strict doctype validation |

---

## TECHFINITE CODE REPOSITORY

All migration fixes are in:
```
https://github.com/techfinite-org/tally_migration
Branch: dsq-migration-fixes
Key file: tally_migration/gc_tally_migration/doctype/gc_tally_migration/gc_tally_migration.py
```

**Key fixes already in code** (do NOT re-implement):
- Dup check on import (tally_guid → voucher_no+date fallback)
- `create_fiscal_years()` handles Purchase Order `transaction_date`
- `create_price_list()` skips if already exists
- `log()` uses `ignore_version=True`
- `is_last` uses `db.set_value()` not `self.save()`
- `get_voucher_items()` guards `ACTUALQTY`, parses RATE, sets `rate` field
- `ACCOUNTINGALLOCATIONS.LIST` fallback for ledger resolution
- Price List disable commented out

**DSQ-specific voucher type lists** — update these for each new client:
```python
SALES_VOUCHER_TYPES = ["Sales", "Credit Note", "GST SALES", "SLEEP STUDY",
                        "Rental Income", "Delivery Note"]
PURCHASE_VOUCHER_TYPES = ["Purchase", "Debit Note", "PURCHASE", "PURCHASE - 5%",
                           "PURCHASE - 18%", "Purchase Assets"]
PURCHASE_ORDER_TYPES = ["Purchase Order"]
```

---

## FIRST THING TO DO IN ANY NEW MIGRATION SESSION

1. Ask for bench name, site name, company name, company abbreviation
2. Verify the Techfinite fork is installed: `bench version | grep tally`
3. Check ERPNext company setup: Cost Center, Warehouse, Chart of Accounts
4. Confirm Tally export files are ready and accessible
5. Start with Phase 0 checklist before touching any data
