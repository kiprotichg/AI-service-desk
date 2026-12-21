"""ERP lookups the assistant may call while answering (Gemini function calling).

Most lookups are fixed, parameterised SELECTs on the configured company (ERP_COMPANY).
The general tools (list_tables, describe_table, run_query) let the model read any other
table of that company with its own SELECT. Everything runs through erp.query (read-only,
always rolled back). Payroll, HR, bank and system tables and private columns are for
admins only (see FULL_ACCESS).

Who may use them: users whose email domain is in ERP_ALLOWED_EMAIL_DOMAINS.
"""
import contextvars
import datetime as dt
import decimal
import logging
import re
import time

from flask import current_app

from . import erp

log = logging.getLogger(__name__)

NAV_EMPTY_DATE = dt.datetime(1753, 1, 1)

# NAV option fields are stored as numbers.
CUSTOMER_BLOCKED = {0: "not blocked", 1: "blocked for shipping", 2: "blocked for invoicing",
                    3: "blocked for everything"}
ITEM_STATUS = {0: "none", 1: "own service item", 2: "installed", 3: "temporarily installed",
               4: "defective"}
CONTRACT_TYPE = {0: "quote", 1: "contract", 2: "template"}
CONTRACT_STATUS = {0: "not signed", 1: "signed", 2: "cancelled"}
INVOICE_PERIOD = {0: "monthly", 1: "every two months", 2: "quarterly", 3: "half-yearly",
                  4: "yearly", 5: "none"}

# NAV stores date formulas (e.g. "1Y") with each unit as a control character.
_DF_UNITS = {"\x01": ("C", "current"), "\x02": ("D", "day"), "\x03": ("WD", "weekday"),
             "\x04": ("W", "week"), "\x05": ("M", "month"), "\x06": ("Q", "quarter"),
             "\x07": ("Y", "year")}
_DF_PART = re.compile(r"([+-]?)(\d*)([\x01-\x07])")


def nav_date_formula(value):
    """NAV date formula -> readable text: "1\x07" -> "1Y (1 year)", "" -> None.
    Anything that isn't a date formula is returned unchanged."""
    if not value:
        return None
    code, words = "", []
    for sign, digits, unit in _DF_PART.findall(value):
        short, name = _DF_UNITS[unit]
        code += f"{sign}{digits}{short}"
        if short == "C":
            words.append("current period")
        else:
            n = int(digits or 1)
            words.append(f"{'-' if sign == '-' else ''}{n} {name}{'' if n == 1 else 's'}")
    return f"{code} ({', '.join(words)})" if code else value


# ------------------------------------------------------------- who may use them
def allowed_domains(app=None):
    raw = (app or current_app).config.get("ERP_ALLOWED_EMAIL_DOMAINS", "")
    return {d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()}


def allowed_emails(app=None):
    raw = (app or current_app).config.get("ERP_ALLOWED_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if "@" in e}


def user_may_use(user, app=None):
    """ERP lookups need ERP settings, a signed-in user with a confirmed email, and that
    email's domain in ERP_ALLOWED_EMAIL_DOMAINS or the address in ERP_ALLOWED_EMAILS."""
    if user is None or not erp.erp_enabled(app):
        return False
    cfg = (app or current_app).config
    if cfg.get("REQUIRE_EMAIL_VERIFICATION", True) and not getattr(user, "email_verified", False):
        return False   # the domain only counts once they've proved they own the address
    if not (app or current_app).config.get("ERP_COMPANY"):
        return False
    email = (user.email or "").strip().lower()
    return email.rsplit("@", 1)[-1] in allowed_domains(app) or email in allowed_emails(app)


# ------------------------------------------------------------------ helpers
def _like(text):
    """A LIKE pattern for text anywhere in a value, with wildcards in the input escaped."""
    text = (text or "").strip()[:60].upper()   # compared with UPPER(column): case doesn't matter
    return "%" + text.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]") + "%"


def _clean(value):
    if isinstance(value, dt.datetime):
        return None if value <= NAV_EMPTY_DATE else value.date().isoformat()
    if isinstance(value, dt.date):   # e.g. CAST(GETDATE() AS date)
        return None if value <= NAV_EMPTY_DATE.date() else value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, str):
        return value.strip()
    return value


def _rows(rows):
    return [{k: _clean(v) for k, v in r.items()} for r in rows]


def _t(table):
    return erp.company_table(table)


# ------------------------------------------------------------------ lookups
def find_customers(query):
    """Customers whose number or name contains the text."""
    rows = erp.query(
        f"SELECT TOP 10 c.[No_] AS number, c.[Name] AS name, c.[City] AS city, "
        f"c.[Salesperson Code] AS salesperson, c.[Payment Terms Code] AS payment_terms, "
        f"c.[Blocked] AS blocked, c.[Responsibility Center] AS responsibility_center, "
        f"(SELECT COUNT(*) FROM {_t('Service Item')} i WHERE i.[Customer No_] = c.[No_]) AS service_items "
        f"FROM {_t('Customer')} c "
        f"WHERE c.[No_] = :exact OR UPPER(c.[Name]) LIKE :like OR UPPER(c.[Search Name]) LIKE :like "
        f"ORDER BY CASE WHEN c.[No_] = :exact THEN 0 ELSE 1 END, c.[Name]",
        {"exact": (query or "").strip().upper(), "like": _like(query)})
    out = _rows(rows)
    for r in out:
        r["blocked"] = CUSTOMER_BLOCKED.get(r["blocked"], r["blocked"])
    return {"customers": out, "note": "Showing at most 10 matches." if len(out) == 10 else ""}


def customer_services(customer_no, group=""):
    """A customer's service items (guard posts, alarms, cash in transit...) and totals by group."""
    params = {"cust": (customer_no or "").strip().upper(), "group": (group or "").strip().upper()}
    group_filter = "AND (:group = '' OR i.[Service Item Group Code] = :group)"
    items = erp.query(
        f"SELECT TOP 40 i.[No_] AS number, i.[Description] AS description, "
        f"i.[Service Item Group Code] AS group_code, g.[Description] AS group_name, i.[Status] AS status, "
        f"i.[Response Time (Hours)] AS response_time_hours, i.[Last Service Date] AS last_service_date, "
        f"i.[Installation Date] AS installation_date, i.[Warranty Ending Date (Labor)] AS warranty_ends "
        f"FROM {_t('Service Item')} i LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] "
        f"WHERE i.[Customer No_] = :cust {group_filter} ORDER BY i.[No_]", params)
    totals = erp.query(
        f"SELECT i.[Service Item Group Code] AS group_code, MAX(g.[Description]) AS group_name, COUNT(*) AS items "
        f"FROM {_t('Service Item')} i LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] "
        f"WHERE i.[Customer No_] = :cust {group_filter} GROUP BY i.[Service Item Group Code] ORDER BY items DESC",
        params)
    out = _rows(items)
    for r in out:
        r["status"] = ITEM_STATUS.get(r["status"], r["status"])
    total = sum(t["items"] for t in totals)
    return {"customer_no": params["cust"], "total_items": total, "by_group": _rows(totals),
            "items": out, "note": f"Listing the first {len(out)} of {total}." if total > len(out) else ""}


def service_item(number_or_text):
    """One service item by number (with recent changes), or items whose description matches."""
    key = (number_or_text or "").strip()
    select = (f"SELECT TOP 10 i.[No_] AS number, i.[Description] AS description, i.[Customer No_] AS customer_no, "
              f"c.[Name] AS customer_name, i.[Service Item Group Code] AS group_code, g.[Description] AS group_name, "
              f"i.[Status] AS status, i.[Response Time (Hours)] AS response_time_hours, "
              f"i.[Installation Date] AS installation_date, i.[Last Service Date] AS last_service_date, "
              f"i.[Warranty Starting Date (Labor)] AS warranty_starts, i.[Warranty Ending Date (Labor)] AS warranty_ends, "
              f"i.[Default Contract Value] AS default_contract_value "
              f"FROM {_t('Service Item')} i LEFT JOIN {_t('Customer')} c ON c.[No_] = i.[Customer No_] "
              f"LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] ")
    items = erp.query(select + "WHERE i.[No_] = :exact", {"exact": key.upper()})
    if not items:
        items = erp.query(select + "WHERE UPPER(i.[Description]) LIKE :like OR UPPER(i.[Search Description]) LIKE :like "
                          "ORDER BY i.[No_]", {"like": _like(key)})
    out = _rows(items)
    for r in out:
        r["status"] = ITEM_STATUS.get(r["status"], r["status"])
    result = {"items": out}
    if len(out) == 1:
        result["recent_changes"] = _rows(erp.query(
            f"SELECT TOP 10 [Change Date] AS date, [Event No_] AS event_no, [After] AS new_value "
            f"FROM {_t('Service Item Log')} WHERE [Service Item No_] = :no "
            f"ORDER BY [Change Date] DESC, [Entry No_] DESC", {"no": out[0]["number"]}))
    return result


def service_summary(group=""):
    """How many service items there are per group (or in one group), and per status."""
    params = {"group": (group or "").strip().upper(), "like": _like(group)}
    where = ("WHERE (:group = '' OR i.[Service Item Group Code] = :group OR UPPER(g.[Description]) LIKE :like)")
    by_group = erp.query(
        f"SELECT TOP 25 i.[Service Item Group Code] AS group_code, MAX(g.[Description]) AS group_name, "
        f"COUNT(*) AS items, COUNT(DISTINCT i.[Customer No_]) AS customers "
        f"FROM {_t('Service Item')} i LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] "
        f"{where} GROUP BY i.[Service Item Group Code] ORDER BY items DESC", params)
    by_status = erp.query(
        f"SELECT i.[Status] AS status, COUNT(*) AS items FROM {_t('Service Item')} i "
        f"LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] {where} "
        f"GROUP BY i.[Status]", params)
    groups = _rows(by_group)
    for r in groups:
        r["group_code"] = r["group_code"] or "(no group)"
    return {"by_group": groups,
            "by_status": [{"status": ITEM_STATUS.get(r["status"], r["status"]), "items": r["items"]}
                          for r in by_status]}


def find_contracts(query):
    """Service contracts by contract number or customer number."""
    key = (query or "").strip().upper()
    rows = erp.query(
        f"SELECT TOP 15 h.[Contract No_] AS contract_no, h.[Contract Type] AS type, h.[Status] AS status, "
        f"h.[Description] AS description, h.[Customer No_] AS customer_no, c.[Name] AS customer_name, "
        f"h.[Starting Date] AS starting_date, h.[Expiration Date] AS expiration_date, "
        f"h.[Next Invoice Date] AS next_invoice_date, h.[Next Invoice Period Start] AS next_period_start, "
        f"h.[Next Invoice Period End] AS next_period_end, h.[Annual Amount] AS annual_amount, "
        f"h.[Price Update Period] AS price_update_period, h.[Service Period] AS service_period, "
        f"h.[Invoice Period] AS invoice_period, h.[Payment Terms Code] AS payment_terms, "
        f"h.[Salesperson Code] AS salesperson_code, sp.[Name] AS salesperson_name, "
        f"h.[Responsibility Center] AS responsibility_center, rc.[Name] AS responsibility_center_name "
        f"FROM {_t('Service Contract Header')} h LEFT JOIN {_t('Customer')} c ON c.[No_] = h.[Customer No_] "
        f"LEFT JOIN {_t('Salesperson_Purchaser')} sp ON sp.[Code] = h.[Salesperson Code] "
        f"LEFT JOIN {_t('Responsibility Center')} rc ON rc.[Code] = h.[Responsibility Center] "
        f"WHERE h.[Contract No_] = :key OR h.[Customer No_] = :key OR UPPER(h.[Description]) LIKE :like "
        f"ORDER BY h.[Contract No_]", {"key": key, "like": _like(query)})
    out = _rows(rows)
    for r in out:
        r["type"] = CONTRACT_TYPE.get(r["type"], r["type"])
        r["status"] = CONTRACT_STATUS.get(r["status"], r["status"])
        r["price_update_period"] = nav_date_formula(r.get("price_update_period"))
        r["service_period"] = nav_date_formula(r.get("service_period"))
        r["invoice_period"] = INVOICE_PERIOD.get(r.get("invoice_period"), r.get("invoice_period"))
    return {"contracts": out}


# A contract counts as active when it's a signed contract (not a quote), it has
# started, and it hasn't expired (NAV's empty date, 1753-01-01, means no expiry).
_TODAY = "CAST(GETDATE() AS date)"
_ACTIVE = (f"h.[Contract Type] = 1 AND h.[Status] = 1 AND h.[Starting Date] <= {_TODAY} "
           f"AND (h.[Expiration Date] < '1753-01-02' OR h.[Expiration Date] >= {_TODAY})")
_CONTRACT_LISTS = {
    "active": _ACTIVE,
    "signed": "h.[Status] = 1",
    "not signed": "h.[Status] = 0",
    "cancelled": "h.[Status] = 2",
    "expiring": f"{_ACTIVE} AND h.[Expiration Date] >= '1753-01-02' "
                f"AND h.[Expiration Date] < DATEADD(day, 60, {_TODAY})",
    "invoice due": f"{_ACTIVE} AND h.[Next Invoice Date] >= {_TODAY} "
                   f"AND h.[Next Invoice Date] < DATEADD(day, 30, {_TODAY})",
    "invoice overdue": f"{_ACTIVE} AND h.[Next Invoice Date] >= '1753-01-02' "
                       f"AND h.[Next Invoice Date] < {_TODAY}",
    "all": "1 = 1",
}


def contract_summary(show="active"):
    """Contract totals (active, signed, not signed, cancelled, expiring, invoices due)
    and a list of the contracts in one of those groups."""
    show = (show or "active").strip().lower()
    if show not in _CONTRACT_LISTS:
        show = "active"
    flag = lambda cond: f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END)"
    totals = erp.query(
        f"SELECT {_TODAY} AS as_of, COUNT(*) AS all_records, "
        f"{flag('h.[Contract Type] = 1')} AS contracts, {flag('h.[Contract Type] = 0')} AS quotes, "
        f"{flag(_ACTIVE)} AS active, {flag('h.[Status] = 1')} AS signed, "
        f"{flag('h.[Status] = 0')} AS not_signed, {flag('h.[Status] = 2')} AS cancelled, "
        f"{flag(_CONTRACT_LISTS['expiring'])} AS expiring_within_60_days, "
        f"{flag(_CONTRACT_LISTS['invoice due'])} AS invoices_due_within_30_days, "
        f"{flag(_CONTRACT_LISTS['invoice overdue'])} AS invoices_overdue, "
        f"SUM(CASE WHEN {_ACTIVE} THEN h.[Annual Amount] ELSE 0 END) AS active_annual_amount, "
        f"COUNT(DISTINCT CASE WHEN {_ACTIVE} THEN NULLIF(h.[Customer No_], '') END) AS active_customers "
        f"FROM {_t('Service Contract Header')} h")
    listed = erp.query(
        f"SELECT TOP 30 h.[Contract No_] AS contract_no, h.[Description] AS description, "
        f"h.[Status] AS status, h.[Customer No_] AS customer_no, c.[Name] AS customer_name, "
        f"h.[Starting Date] AS starting_date, h.[Expiration Date] AS expiration_date, "
        f"h.[Next Invoice Date] AS next_invoice_date, h.[Annual Amount] AS annual_amount "
        f"FROM {_t('Service Contract Header')} h LEFT JOIN {_t('Customer')} c ON c.[No_] = h.[Customer No_] "
        f"WHERE {_CONTRACT_LISTS[show]} ORDER BY h.[Contract No_]")
    out = _rows(listed)
    for r in out:
        r["status"] = CONTRACT_STATUS.get(r["status"], r["status"])
    summary = _rows(totals)[0] if totals else {}
    shown_total = {"active": "active", "signed": "signed", "not signed": "not_signed",
                   "cancelled": "cancelled", "expiring": "expiring_within_60_days",
                   "invoice due": "invoices_due_within_30_days",
                   "invoice overdue": "invoices_overdue", "all": "all_records"}[show]
    count = summary.get(shown_total) or 0
    return {"summary": summary,
            "definition_of_active": "signed contract that has started and has not expired",
            "list": show, "contracts": out,
            "note": f"Listing the first {len(out)} of {count}." if count > len(out) else ""}


# Every business field of a contract header (technical ones like No. Series and
# dimension set IDs are left out). (column, name in the answer)
_CONTRACT_FIELDS = [
    ("Contract No_", "contract_no"), ("Contract Type", "type"), ("Status", "status"),
    ("Change Status", "change_status"), ("Description", "description"),
    ("Description 2", "description_2"), ("Customer No_", "customer_no"),
    ("Contact No_", "contact_no"), ("Contact Name", "contact_name"), ("Phone No_", "phone"),
    ("E-Mail", "email"), ("Fax No_", "fax"), ("Your Reference", "your_reference"),
    ("Bill-to Customer No_", "bill_to_customer_no"), ("Bill-to Contact No_", "bill_to_contact_no"),
    ("Bill-to Contact", "bill_to_contact"), ("Ship-to Code", "ship_to_code"),
    ("Salesperson Code", "salesperson_code"), ("Responsibility Center", "responsibility_center"),
    ("Serv_ Contract Acc_ Gr_ Code", "contract_account_group"), ("Contract Group Code", "contract_group"),
    ("Service Zone Code", "service_zone"), ("Service Order Type", "service_order_type"),
    ("Currency Code", "currency"), ("Payment Terms Code", "payment_terms"),
    ("Starting Date", "starting_date"), ("First Service Date", "first_service_date"),
    ("Expiration Date", "expiration_date"), ("Accept Before", "accept_before"),
    ("Suspension Date", "suspension_date"), ("Termination Date", "termination_date"),
    ("Cancel Reason Code", "cancel_reason"), ("Invoice Period", "invoice_period"),
    ("Last Invoice Date", "last_invoice_date"), ("Last Invoice Period End", "last_invoice_period_end"),
    ("Next Invoice Date", "next_invoice_date"), ("Next Invoice Period Start", "next_period_start"),
    ("Next Invoice Period End", "next_period_end"), ("Next Invoice Period", "next_invoice_period"),
    ("Annual Amount", "annual_amount"), ("Amount per Period", "amount_per_period"),
    ("Max_ Labor Unit Price", "max_labor_unit_price"), ("Prepaid", "prepaid"),
    ("Invoice after Service", "invoice_after_service"), ("Combine Invoices", "combine_invoices"),
    ("Contract Lines on Invoice", "contract_lines_on_invoice"),
    ("Automatic Credit Memos", "automatic_credit_memos"), ("Response Time (Hours)", "response_time_hours"),
    ("Service Period", "service_period"), ("Contract Period", "contract_period"),
    ("Price Update Period", "price_update_period"), ("Last Price Update Date", "last_price_update_date"),
    ("Next Price Update Date", "next_price_update_date"), ("Last Price Update _", "last_price_update_percent"),
    ("Price Inv_ Increase Code", "price_increase_code"), ("Quote No_", "quote_no"),
    ("Template No_", "template_no"), ("Probability", "probability"), ("Billing Status", "billing_status"),
    ("Insurance Contract Type", "insurance_contract_type"),
    ("Insurance Policy Number", "insurance_policy_number"), ("Property Type", "property_type"),
    ("Shortcut Dimension 1 Code", "dimension_1"), ("Shortcut Dimension 2 Code", "dimension_2"),
]
_YES_NO_FIELDS = ("prepaid", "invoice_after_service", "combine_invoices", "contract_lines_on_invoice",
                  "automatic_credit_memos")
_DATE_FORMULA_FIELDS = ("service_period", "contract_period", "price_update_period")
_CHANGE_STATUS = {0: "open", 1: "locked"}
_LINE_FIELDS = [
    ("Line No_", "line_no"), ("Service Item No_", "service_item_no"), ("Description", "description"),
    ("Serial No_", "serial_no"), ("Service Item Group Code", "group_code"), ("Item No_", "item_no"),
    ("Quantity", "quantity"), ("Unit of Measure Code", "unit"), ("Line Value", "line_value"),
    ("Line Discount _", "discount_percent"), ("Line Discount Amount", "discount_amount"),
    ("Line Amount", "line_amount"), ("Line Cost", "line_cost"), ("Profit", "profit"),
    ("Starting Date", "starting_date"), ("Contract Expiration Date", "expiration_date"),
    ("Service Period", "service_period"), ("Response Time (Hours)", "response_time_hours"),
    ("Last Service Date", "last_service_date"), ("Last Planned Service Date", "last_planned_service_date"),
    ("Next Planned Service Date", "next_planned_service_date"),
    ("Last Preventive Maint_ Date", "last_preventive_maintenance_date"),
    ("Invoiced to Date", "invoiced_to_date"), ("Credited", "credited"), ("Ship-to Code", "ship_to_code"),
]


def contract_details(contract_no):
    """Everything about one contract: all header fields (customer, contact, billing,
    dates, invoicing, prices, periods, cancellation) and its lines (the service items it
    covers, with quantities, prices, discounts, profit and service dates)."""
    key = (contract_no or "").strip().upper()
    head_cols = ", ".join(f"h.[{col}] AS {name}" for col, name in _CONTRACT_FIELDS)
    head = erp.query(
        f"SELECT TOP 1 {head_cols}, c.[Name] AS customer_name, b.[Name] AS bill_to_customer_name, "
        f"sp.[Name] AS salesperson_name, rc.[Name] AS responsibility_center_name "
        f"FROM {_t('Service Contract Header')} h "
        f"LEFT JOIN {_t('Customer')} c ON c.[No_] = h.[Customer No_] "
        f"LEFT JOIN {_t('Customer')} b ON b.[No_] = h.[Bill-to Customer No_] "
        f"LEFT JOIN {_t('Salesperson_Purchaser')} sp ON sp.[Code] = h.[Salesperson Code] "
        f"LEFT JOIN {_t('Responsibility Center')} rc ON rc.[Code] = h.[Responsibility Center] "
        f"WHERE h.[Contract No_] = :key ORDER BY h.[Contract Type] DESC", {"key": key})
    if not head:
        return {"contract_no": key, "found": False}
    contract = _rows(head)[0]
    contract["type"] = CONTRACT_TYPE.get(contract["type"], contract["type"])
    contract["status"] = CONTRACT_STATUS.get(contract["status"], contract["status"])
    contract["change_status"] = _CHANGE_STATUS.get(contract["change_status"], contract["change_status"])
    contract["invoice_period"] = INVOICE_PERIOD.get(contract["invoice_period"], contract["invoice_period"])
    for f in _YES_NO_FIELDS:
        contract[f] = bool(contract[f])
    for f in _DATE_FORMULA_FIELDS:
        contract[f] = nav_date_formula(contract[f])
    # Leave out empty fields so the answer stays readable.
    contract = {k: v for k, v in contract.items() if v not in ("", None) or k in ("status", "type")}
    line_cols = ", ".join(f"l.[{col}] AS {name}" for col, name in _LINE_FIELDS)
    lines = erp.query(
        f"SELECT TOP 100 {line_cols}, g.[Description] AS group_name "
        f"FROM {_t('Service Contract Line')} l "
        f"LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = l.[Service Item Group Code] "
        f"WHERE l.[Contract No_] = :key ORDER BY l.[Line No_]", {"key": key})
    out_lines = []
    for r in _rows(lines):
        r["service_period"] = nav_date_formula(r.get("service_period"))
        r["credited"] = bool(r.get("credited"))
        out_lines.append({k: v for k, v in r.items() if v not in ("", None)})
    total = sum(r.get("line_amount") or 0 for r in out_lines)
    return {"found": True, "contract": contract, "lines": out_lines,
            "line_count": len(out_lines), "lines_total_amount": round(total, 2)}


def blocked_customers():
    """Customers that are blocked, and how many."""
    counted = erp.query(f"SELECT COUNT(*) AS n FROM {_t('Customer')} WHERE [Blocked] <> 0")
    count = counted[0]["n"] if counted else 0
    rows = erp.query(f"SELECT TOP 25 [No_] AS number, [Name] AS name, [Blocked] AS blocked "
                     f"FROM {_t('Customer')} WHERE [Blocked] <> 0 ORDER BY [Name]")
    out = _rows(rows)
    for r in out:
        r["blocked"] = CUSTOMER_BLOCKED.get(r["blocked"], r["blocked"])
    return {"blocked_count": count, "customers": out}


def _int(value, default, low, high):
    """A whole number from the model's argument, kept within [low, high]."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _flag(cond):
    return f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END)"


def rank_customers(by="services", group="", limit="10"):
    """Top customers by number of service items (optionally in one group), by number of
    active contracts, or by yearly value of active contracts."""
    by = (by or "services").strip().lower().replace(" ", "_")
    n = _int(limit, 10, 1, 25)
    if by in ("contract_value", "value", "annual_amount", "yearly_value"):
        by, order = "contract_value", "active_annual_amount DESC"
    elif by in ("contracts", "active_contracts"):
        by, order = "contracts", "active_contracts DESC, active_annual_amount DESC"
    else:
        by, order = "services", ""
    if by == "services":
        rows = erp.query(
            f"SELECT TOP {n} i.[Customer No_] AS number, MAX(c.[Name]) AS name, COUNT(*) AS service_items, "
            f"COUNT(DISTINCT NULLIF(i.[Service Item Group Code], '')) AS service_groups "
            f"FROM {_t('Service Item')} i LEFT JOIN {_t('Customer')} c ON c.[No_] = i.[Customer No_] "
            f"LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] "
            f"WHERE i.[Customer No_] <> '' AND (:grp = '' OR i.[Service Item Group Code] = :grp "
            f"OR UPPER(g.[Description]) LIKE :glike) "
            f"GROUP BY i.[Customer No_] ORDER BY service_items DESC",
            {"grp": (group or "").strip().upper(), "glike": _like(group)})
    else:
        rows = erp.query(
            f"SELECT TOP {n} h.[Customer No_] AS number, MAX(c.[Name]) AS name, COUNT(*) AS active_contracts, "
            f"SUM(h.[Annual Amount]) AS active_annual_amount "
            f"FROM {_t('Service Contract Header')} h LEFT JOIN {_t('Customer')} c ON c.[No_] = h.[Customer No_] "
            f"WHERE {_ACTIVE} AND h.[Customer No_] <> '' GROUP BY h.[Customer No_] ORDER BY {order}")
    return {"ranked_by": by, "group": group or None, "customers": _rows(rows)}


# Ways to group customers: (column, optional (table, label column) giving a readable name)
_BREAKDOWNS = {
    "city": ("c.[City]", None),
    "salesperson": ("c.[Salesperson Code]", ("Salesperson_Purchaser", "[Name]")),
    "payment_terms": ("c.[Payment Terms Code]", ("Payment Terms", "[Description]")),
    "responsibility_center": ("c.[Responsibility Center]", ("Responsibility Center", "[Name]")),
    "blocked": ("c.[Blocked]", None),
}
_BREAKDOWN_WORDS = {"sales_person": "salesperson", "salesman": "salesperson", "payment": "payment_terms",
                    "terms": "payment_terms", "branch": "responsibility_center",
                    "center": "responsibility_center", "centre": "responsibility_center",
                    "town": "city", "location": "city", "status": "blocked"}


def customer_breakdown(by="city", limit="15"):
    """How customers (and their service items) are spread by city, salesperson, payment
    terms, responsibility center or blocked status."""
    key = (by or "city").strip().lower().replace(" ", "_")
    key = _BREAKDOWN_WORDS.get(key, key)
    if key not in _BREAKDOWNS:
        key = "city"
    col, lookup = _BREAKDOWNS[key]
    n = _int(limit, 15, 1, 40)
    join, label = "", "NULL"
    if lookup:
        join = f"LEFT JOIN {_t(lookup[0])} x ON x.[Code] = {col} "
        label = f"MAX(x.{lookup[1]})"
    services = f"(SELECT [Customer No_] AS cust, COUNT(*) AS n FROM {_t('Service Item')} GROUP BY [Customer No_]) s"
    rows = erp.query(
        f"SELECT TOP {n} {col} AS value, {label} AS label, COUNT(*) AS customers, "
        f"SUM(COALESCE(s.n, 0)) AS service_items FROM {_t('Customer')} c "
        f"LEFT JOIN {services} ON s.cust = c.[No_] {join}"
        f"GROUP BY {col} ORDER BY customers DESC")
    distinct = erp.query(f"SELECT COUNT(DISTINCT {col}) AS n FROM {_t('Customer')} c")
    out = _rows(rows)
    for r in out:
        if key == "blocked":
            r["value"] = CUSTOMER_BLOCKED.get(r["value"], r["value"])
        elif r["value"] in ("", None):
            r["value"] = "(not set)"
    groups = distinct[0]["n"] if distinct else len(out)
    return {"by": key, "groups": groups, "breakdown": out,
            "note": f"Showing the {len(out)} largest of {groups}." if groups > len(out) else ""}


def services_at_location(place, group=""):
    """Service items whose description mentions a place or site (e.g. 'Kisumu', 'ATM',
    'Westlands'), with totals per service group and per customer."""
    place = (place or "").strip()
    if len(place) < 2:
        return {"error": "Give a place or site name of at least 2 letters."}
    params = {"like": _like(place), "grp": (group or "").strip().upper(), "glike": _like(group)}
    base = (f"FROM {_t('Service Item')} i "
            f"LEFT JOIN {_t('Service Item Group')} g ON g.[Code] = i.[Service Item Group Code] "
            f"LEFT JOIN {_t('Customer')} c ON c.[No_] = i.[Customer No_] "
            f"WHERE (UPPER(i.[Description]) LIKE :like OR UPPER(i.[Description 2]) LIKE :like "
            f"OR UPPER(i.[Search Description]) LIKE :like) "
            f"AND (:grp = '' OR i.[Service Item Group Code] = :grp OR UPPER(g.[Description]) LIKE :glike) ")
    totals = erp.query(f"SELECT COUNT(*) AS service_items, COUNT(DISTINCT i.[Customer No_]) AS customers {base}",
                       params)
    by_group = erp.query(
        f"SELECT TOP 15 i.[Service Item Group Code] AS group_code, MAX(g.[Description]) AS group_name, "
        f"COUNT(*) AS items {base} GROUP BY i.[Service Item Group Code] ORDER BY items DESC", params)
    by_customer = erp.query(
        f"SELECT TOP 10 i.[Customer No_] AS customer_no, MAX(c.[Name]) AS customer_name, COUNT(*) AS items "
        f"{base} GROUP BY i.[Customer No_] ORDER BY items DESC", params)
    examples = erp.query(
        f"SELECT TOP 10 i.[No_] AS number, i.[Description] AS description, i.[Customer No_] AS customer_no "
        f"{base} ORDER BY i.[No_]", params)
    summary = _rows(totals)[0] if totals else {"service_items": 0, "customers": 0}
    groups = _rows(by_group)
    for r in groups:
        r["group_code"] = r["group_code"] or "(no group)"
    return {"place": place, "group": group or None, **summary, "by_group": groups,
            "by_customer": _rows(by_customer), "examples": _rows(examples)}


def recent_service_changes(days="7", customer_no=""):
    """What changed on service items in the last N days (from the change log), optionally
    for one customer: totals, changes per day and the most-changed items."""
    d = _int(days, 7, 1, 90)
    params = {"neg": -d, "cust": (customer_no or "").strip().upper()}
    base = (f"FROM {_t('Service Item Log')} l JOIN {_t('Service Item')} i ON i.[No_] = l.[Service Item No_] "
            f"WHERE l.[Change Date] >= DATEADD(day, :neg, CAST(GETDATE() AS date)) "
            f"AND (:cust = '' OR i.[Customer No_] = :cust) ")
    totals = erp.query(f"SELECT COUNT(*) AS changes, COUNT(DISTINCT l.[Service Item No_]) AS items_changed {base}",
                       params)
    per_day = erp.query(
        f"SELECT TOP 14 CAST(l.[Change Date] AS date) AS day, COUNT(*) AS changes {base} "
        f"GROUP BY CAST(l.[Change Date] AS date) ORDER BY day DESC", params)
    top_items = erp.query(
        f"SELECT TOP 10 l.[Service Item No_] AS number, MAX(i.[Description]) AS description, "
        f"MAX(i.[Customer No_]) AS customer_no, COUNT(*) AS changes, MAX(l.[Change Date]) AS last_change "
        f"{base} GROUP BY l.[Service Item No_] ORDER BY changes DESC", params)
    summary = _rows(totals)[0] if totals else {"changes": 0, "items_changed": 0}
    return {"days": d, "customer_no": params["cust"] or None, **summary,
            "per_day": _rows(per_day), "most_changed_items": _rows(top_items)}


def customers_without_active_contract(min_services="1", limit="20"):
    """Customers that have service items but no active contract (a follow-up list for
    sales), with how many service items each has."""
    m = _int(min_services, 1, 1, 1000)
    n = _int(limit, 20, 1, 40)
    no_contract = (f"NOT EXISTS (SELECT 1 FROM {_t('Service Contract Header')} h "
                   f"WHERE h.[Customer No_] = i.[Customer No_] AND {_ACTIVE})")
    grouped = (f"FROM {_t('Service Item')} i LEFT JOIN {_t('Customer')} c ON c.[No_] = i.[Customer No_] "
               f"WHERE i.[Customer No_] <> '' AND {no_contract} "
               f"GROUP BY i.[Customer No_] HAVING COUNT(*) >= :m")
    rows = erp.query(f"SELECT TOP {n} i.[Customer No_] AS number, MAX(c.[Name]) AS name, "
                     f"COUNT(*) AS service_items {grouped} ORDER BY service_items DESC", {"m": m})
    total = erp.query(f"SELECT COUNT(*) AS n FROM (SELECT i.[Customer No_] AS cust {grouped}) x", {"m": m})
    count = total[0]["n"] if total else len(rows)
    return {"min_services": m, "customers_without_active_contract": count, "customers": _rows(rows),
            "note": f"Listing the top {len(rows)} of {count} by service items." if count > len(rows) else ""}


def contract_trend(months="12"):
    """Contracts started per month over the last N months, with how many are signed and
    their yearly value."""
    m = _int(months, 12, 1, 36)
    rows = erp.query(
        f"SELECT YEAR(h.[Starting Date]) AS y, MONTH(h.[Starting Date]) AS mo, COUNT(*) AS contracts_started, "
        f"SUM(CASE WHEN h.[Status] = 1 THEN 1 ELSE 0 END) AS signed, SUM(h.[Annual Amount]) AS annual_amount "
        f"FROM {_t('Service Contract Header')} h "
        f"WHERE h.[Starting Date] >= DATEADD(month, :neg, CAST(GETDATE() AS date)) "
        f"GROUP BY YEAR(h.[Starting Date]), MONTH(h.[Starting Date]) ORDER BY y, mo", {"neg": -m})
    out = [{"month": f"{r['y']:04d}-{r['mo']:02d}",
            **{k: _clean(v) for k, v in r.items() if k not in ("y", "mo")}} for r in rows]
    return {"months": m, "per_month": out}


def data_quality():
    """Gaps in the ERP data that affect answers: service items without a group, customer
    or serial number; customers without city or salesperson; unsigned or incomplete contracts."""
    empty = "''"
    no_date = "'1753-01-02'"
    items = erp.query(
        f"SELECT COUNT(*) AS total, "
        f"{_flag('[Service Item Group Code] = ' + empty)} AS without_group, "
        f"{_flag('[Customer No_] = ' + empty)} AS without_customer, "
        f"{_flag('[Serial No_] = ' + empty)} AS without_serial_number, "
        f"{_flag('[Last Service Date] < ' + no_date)} AS never_serviced "
        f"FROM {_t('Service Item')}")
    customers = erp.query(
        f"SELECT COUNT(*) AS total, {_flag('[City] = ' + empty)} AS without_city, "
        f"{_flag('[Salesperson Code] = ' + empty)} AS without_salesperson, "
        f"{_flag('[Blocked] <> 0')} AS blocked FROM {_t('Customer')}")
    contracts = erp.query(
        f"SELECT COUNT(*) AS total, {_flag('h.[Status] = 0')} AS not_signed, "
        f"{_flag('h.[Customer No_] = ' + empty)} AS without_customer, "
        f"{_flag('h.[Description] = ' + empty)} AS without_description, "
        f"{_flag(_ACTIVE + ' AND h.[Next Invoice Date] < ' + no_date)} AS active_without_next_invoice_date "
        f"FROM {_t('Service Contract Header')} h")
    not_invoiced = (f"FROM {_t('Service Contract Header')} h LEFT JOIN {_t('Customer')} c "
                    f"ON c.[No_] = h.[Customer No_] WHERE {_ACTIVE} AND NOT EXISTS (SELECT 1 FROM "
                    f"{_t('Service Ledger Entry')} s WHERE s.[Service Contract No_] = h.[Contract No_] "
                    f"AND s.[Entry Type] = 1)")
    never = erp.query(f"SELECT COUNT(*) AS n {not_invoiced}")
    never_list = erp.query(
        f"SELECT TOP 200 h.[Contract No_] AS contract_no, h.[Customer No_] AS customer_no, "
        f"c.[Name] AS customer_name, h.[Starting Date] AS starting_date, h.[Annual Amount] AS annual_amount "
        f"{not_invoiced} ORDER BY h.[Contract No_]")
    first = lambda rows: _rows(rows)[0] if rows else {}
    out_contracts = first(contracts)
    out_contracts["active_never_invoiced"] = never[0]["n"] if never else 0
    return {"service_items": first(items), "customers": first(customers), "contracts": out_contracts,
            "active_contracts_never_invoiced": _rows(never_list),
            "not_recorded_in_the_erp": "Costs other than staff pay (equipment, transport, overheads) "
                                       "per contract."}


_DATE_ARG = re.compile(r"^\s*(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\s*$")


def _date_arg(text, end=False):
    """A date from the model's argument ("2026-03-15", or "2026-03" for that month), or None."""
    m = _DATE_ARG.match(str(text or ""))
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    try:
        if m.group(3):
            return dt.date(y, mo, int(m.group(3)))
        if end:   # last day of the month
            return dt.date(y + mo // 12, mo % 12 + 1, 1) - dt.timedelta(days=1)
        return dt.date(y, mo, 1)
    except ValueError:
        return None


def contract_billing(contract_no="", customer_no="", date_from="", date_to=""):
    """What was invoiced on service contracts (posted contract invoices in the Service
    Ledger Entry table): totals for one contract, one customer or all of them, per month,
    the top contracts, and the invoices themselves."""
    given_from, given_to = _date_arg(date_from), _date_arg(date_to, end=True)
    start = given_from or dt.date(1753, 1, 2)
    end = given_to or dt.date(9999, 12, 31)
    params = {"c": (contract_no or "").strip().upper(), "cu": (customer_no or "").strip().upper(),
              "df": start, "dt": end}
    # Entry Type 1 = sale (what was invoiced). Sales are stored as negative amounts.
    base = (f"FROM {_t('Service Ledger Entry')} s "
            f"WHERE s.[Entry Type] = 1 AND (:c = '' OR s.[Service Contract No_] = :c) "
            f"AND (:cu = '' OR s.[Customer No_] = :cu) "
            f"AND s.[Posting Date] >= :df AND s.[Posting Date] <= :dt ")
    totals = erp.query(
        f"SELECT COUNT(DISTINCT s.[Document No_]) AS invoice_count, -SUM(s.[Amount (LCY)]) AS amount_invoiced, "
        f"COUNT(DISTINCT s.[Service Contract No_]) AS contracts, COUNT(DISTINCT s.[Customer No_]) AS customers, "
        f"MIN(s.[Posting Date]) AS first_invoice, MAX(s.[Posting Date]) AS last_invoice {base}", params)
    per_month = erp.query(
        f"SELECT TOP 60 YEAR(s.[Posting Date]) AS y, MONTH(s.[Posting Date]) AS mo, "
        f"COUNT(DISTINCT s.[Document No_]) AS invoices, -SUM(s.[Amount (LCY)]) AS amount_invoiced {base}"
        f"GROUP BY YEAR(s.[Posting Date]), MONTH(s.[Posting Date]) ORDER BY y DESC, mo DESC", params)
    out = {"contract_no": params["c"] or None, "customer_no": params["cu"] or None,
           "date_from": _clean(given_from) if given_from else None,
           "date_to": _clean(given_to) if given_to else None,
           **(_rows(totals)[0] if totals else {}),
           "per_month": [{"month": f"{r['y']:04d}-{r['mo']:02d}", "invoices": r["invoices"],
                          "amount_invoiced": _clean(r["amount_invoiced"])} for r in reversed(per_month)]}
    if not params["c"]:
        top = erp.query(
            f"SELECT TOP 200 s.[Service Contract No_] AS contract_no, MAX(s.[Customer No_]) AS customer_no, "
            f"MAX(c.[Name]) AS customer_name, COUNT(DISTINCT s.[Document No_]) AS invoices, "
            f"-SUM(s.[Amount (LCY)]) AS amount_invoiced, MAX(s.[Posting Date]) AS last_invoice "
            f"{base.replace('WHERE', 'LEFT JOIN ' + _t('Customer') + ' c ON c.[No_] = s.[Customer No_] WHERE', 1)}"
            f"GROUP BY s.[Service Contract No_] ORDER BY amount_invoiced DESC", params)
        out["contracts_by_amount"] = _rows(top)   # every contract invoiced, biggest first
    if not params["c"] and not params["cu"]:
        by_customer = erp.query(
            f"SELECT TOP 200 s.[Customer No_] AS customer_no, MAX(c.[Name]) AS customer_name, "
            f"COUNT(DISTINCT s.[Service Contract No_]) AS contracts, COUNT(DISTINCT s.[Document No_]) AS invoices, "
            f"-SUM(s.[Amount (LCY)]) AS amount_invoiced "
            f"{base.replace('WHERE', 'LEFT JOIN ' + _t('Customer') + ' c ON c.[No_] = s.[Customer No_] WHERE', 1)}"
            f"GROUP BY s.[Customer No_] ORDER BY amount_invoiced DESC", params)
        out["customers_by_amount"] = _rows(by_customer)   # every customer invoiced, biggest first
    if params["c"] or params["cu"]:
        invoices = erp.query(
            f"SELECT TOP 200 s.[Posting Date] AS date, s.[Document No_] AS invoice_no, "
            f"s.[Service Contract No_] AS contract_no, -SUM(s.[Amount (LCY)]) AS amount, "
            f"MAX(s.[Contract Invoice Period]) AS invoice_period {base}"
            f"GROUP BY s.[Posting Date], s.[Document No_], s.[Service Contract No_] "
            f"ORDER BY s.[Posting Date] DESC", params)
        out["invoices"] = _rows(invoices)
    if not params["c"] and per_month and len(per_month) > 1:
        # Each contract per month, so periods can be compared contract by contract.
        by_month = erp.query(
            f"SELECT TOP 200 s.[Service Contract No_] AS contract_no, YEAR(s.[Posting Date]) AS y, "
            f"MONTH(s.[Posting Date]) AS mo, -SUM(s.[Amount (LCY)]) AS amount_invoiced {base}"
            f"GROUP BY s.[Service Contract No_], YEAR(s.[Posting Date]), MONTH(s.[Posting Date]) "
            f"ORDER BY s.[Service Contract No_], y, mo", params)
        out["contract_per_month"] = [{"contract_no": r["contract_no"], "month": f"{r['y']:04d}-{r['mo']:02d}",
                                      "amount_invoiced": _clean(r["amount_invoiced"])} for r in by_month]
    if out.get("contracts_by_amount") or out.get("contract_per_month"):
        _add_billing_cycles(out, params)
    first = out.get("first_invoice")
    out["period"] = (f"{out['date_from'] or 'the first invoice'} to {out['date_to'] or 'the latest invoice'}"
                     if given_from or given_to else
                     f"all invoices ever posted ({first} to {out.get('last_invoice')})" if first else "all time")
    if not (totals and totals[0]["invoice_count"]):
        out["note"] = "No posted contract invoices match this."
    return out


def _add_billing_cycles(out, params):
    """How often each invoiced contract is billed, and its next invoice date, so a month
    without an invoice on a quarterly or yearly contract isn't mistaken for a drop."""
    cycles = {r["contract_no"]: r for r in erp.query(
        f"SELECT TOP 200 h.[Contract No_] AS contract_no, h.[Invoice Period] AS invoice_period, "
        f"h.[Next Invoice Date] AS next_invoice_date FROM {_t('Service Contract Header')} h "
        f"WHERE EXISTS (SELECT 1 FROM {_t('Service Ledger Entry')} s WHERE s.[Service Contract No_] = "
        f"h.[Contract No_] AND s.[Entry Type] = 1 AND (:cu = '' OR s.[Customer No_] = :cu) "
        f"AND s.[Posting Date] >= :df AND s.[Posting Date] <= :dt)", params)}
    for row in out.get("contracts_by_amount", []):
        c = cycles.get(row["contract_no"])
        if c:
            row["billed"] = INVOICE_PERIOD.get(c["invoice_period"], c["invoice_period"])
            row["next_invoice_date"] = _clean(_day(c["next_invoice_date"]))
            due = _day(c["next_invoice_date"])
            if due and due < dt.date.today():
                row["invoicing_overdue_since"] = _clean(due)
    if out.get("contract_per_month"):
        out["billing_cycles"] = {no: INVOICE_PERIOD.get(c["invoice_period"], c["invoice_period"])
                                 for no, c in cycles.items()}
        out["billing_note"] = ("A contract billed every two months, quarterly, half-yearly or yearly "
                               "has months with no invoice: that isn't a drop in revenue, unless its "
                               "next invoice date is on or before the end of that month, which means "
                               "the invoice was due and wasn't posted.")
        out["next_invoice_dates"] = {no: _clean(_day(c["next_invoice_date"])) for no, c in cycles.items()}


MAX_PROFIT_MONTHS = 12


def _months(start, end):
    """[(year, month), ...] from start to end, at most MAX_PROFIT_MONTHS (the latest kept)."""
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out[-MAX_PROFIT_MONTHS:]


def _month_end(y, m):
    return dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)


def _day(value):
    """A date from the ERP (datetime or date), or None for NAV's empty date (1753-01-01)."""
    if value is None:
        return None
    d = value.date() if isinstance(value, dt.datetime) else value
    return None if d <= dt.date(1753, 1, 1) else d


def contract_profitability(contract_no="", date_from="", date_to=""):
    """Profit per service contract, month by month: revenue, staff cost and profit, so
    months can be compared (e.g. June and July) and falling contracts picked out.
    Admins only: the cost comes from payroll.

    - Revenue: the contract's monthly value (yearly amount / 12) while it runs, because
      contracts billed quarterly or yearly would otherwise look like losses in the months
      between invoices. Monthly-billed contracts (and ones without a yearly amount) use
      what was invoiced that month. Both figures are returned.
    - Staff cost: each person on the contract's time sheets (Time Sheet Detail), their
      gross pay (payroll codes starting with E) plus employer contributions for the month
      (Payroll Transaction Ledger), shared by the part of that month's time spent on this
      contract. Time sheets name resources; the Employee card's Resource No. links them to
      payroll.
    """
    if not FULL_ACCESS.get():
        return {"error": PRIVATE_MESSAGE + " Contract profitability uses payroll costs, so only "
                         "admins can see it; contract_billing shows what was invoiced."}
    end = _date_arg(date_to, end=True) or dt.date.today()
    start = _date_arg(date_from)
    if start is None:   # default: this month and the two before it
        y, m = end.year, end.month - 2
        while m < 1:
            y, m = y - 1, m + 12
        start = dt.date(y, m, 1)
    if start > end:
        start, end = end, start
    months = _months(start, end)
    start = max(start, dt.date(*months[0], 1))
    p = {"c": (contract_no or "").strip().upper(), "df": start, "dt": end, "pf": start.replace(day=1)}
    in_month = lambda y, m, col: f"YEAR({col}) = {int(y)} AND MONTH({col}) = {int(m)}"
    sle, ts = _t('Service Ledger Entry'), _t('Time Sheet Detail')

    rev_cols = ", ".join(
        f"-SUM(CASE WHEN {in_month(y, m, 's.[Posting Date]')} THEN s.[Amount (LCY)] ELSE 0 END) AS rev_{i}"
        for i, (y, m) in enumerate(months))
    revenue = {r["contract_no"]: r for r in erp.query(
        f"SELECT TOP 200 s.[Service Contract No_] AS contract_no, {rev_cols}, "
        f"MIN(s.[Contract Invoice Period]) AS covers_first, MAX(s.[Contract Invoice Period]) AS covers_last "
        f"FROM {sle} s "
        f"WHERE s.[Entry Type] = 1 AND s.[Service Contract No_] <> '' AND (:c = '' OR s.[Service Contract No_] = :c) "
        f"AND s.[Posting Date] >= :df AND s.[Posting Date] <= :dt "
        f"GROUP BY s.[Service Contract No_] ORDER BY -SUM(s.[Amount (LCY)]) DESC", p)}

    cost_cols = ", ".join(
        f"SUM(CASE WHEN x.y = {y} AND x.m = {m} THEN x.cost ELSE 0 END) AS cost_{i}, "
        f"COUNT(DISTINCT CASE WHEN x.y = {y} AND x.m = {m} THEN x.r END) AS staff_{i}, "
        f"COUNT(DISTINCT CASE WHEN x.y = {y} AND x.m = {m} AND x.nopay = 1 THEN x.r END) AS nopay_{i}"
        for i, (y, m) in enumerate(months))
    costs = {r["contract_no"]: r for r in erp.query(
        f"WITH tc AS (SELECT d.[Contract No_] AS c, d.[Resource No_] AS r, YEAR(d.[Date]) AS y, "
        f"MONTH(d.[Date]) AS m, SUM(d.[Quantity]) AS q FROM {ts} d WHERE d.[Resource No_] <> '' "
        f"AND d.[Date] >= :df AND d.[Date] <= :dt "
        f"GROUP BY d.[Contract No_], d.[Resource No_], YEAR(d.[Date]), MONTH(d.[Date])), "
        f"tot AS (SELECT r, y, m, SUM(q) AS qa FROM tc GROUP BY r, y, m), "
        f"emp AS (SELECT e.[Resource No_] AS r, MAX(e.[No_]) AS e FROM {_t('Employee')} e "
        f"WHERE e.[Resource No_] <> '' GROUP BY e.[Resource No_]), "
        f"pay AS (SELECT p.[Employee No] AS e, YEAR(p.[Period]) AS y, MONTH(p.[Period]) AS m, "
        f"SUM(CASE WHEN p.[Code] LIKE 'E%' THEN p.[Amount] ELSE 0 END) + SUM(p.[Employer Amount]) AS cost "
        f"FROM {_t('Payroll Transaction Ledger')} p WHERE p.[Period] >= :pf AND p.[Period] <= :dt "
        f"GROUP BY p.[Employee No], YEAR(p.[Period]), MONTH(p.[Period])), "
        f"x AS (SELECT tc.c, tc.r, tc.y, tc.m, pay.cost * tc.q / NULLIF(tot.qa, 0) AS cost, "
        f"CASE WHEN pay.cost IS NULL THEN 1 ELSE 0 END AS nopay FROM tc "
        f"JOIN tot ON tot.r = tc.r AND tot.y = tc.y AND tot.m = tc.m "
        f"LEFT JOIN emp ON emp.r = tc.r "
        f"LEFT JOIN pay ON pay.e = COALESCE(emp.e, tc.r) AND pay.y = tc.y AND pay.m = tc.m "
        f"WHERE tc.c <> '' AND (:c = '' OR tc.c = :c)) "
        f"SELECT TOP 200 x.c AS contract_no, {cost_cols} FROM x GROUP BY x.c ORDER BY SUM(x.cost) DESC", p)}

    headers = {r["contract_no"]: r for r in erp.query(
        f"SELECT TOP 200 h.[Contract No_] AS contract_no, h.[Customer No_] AS customer_no, "
        f"c.[Name] AS customer_name, h.[Invoice Period] AS invoice_period, h.[Annual Amount] AS annual_amount, "
        f"h.[Status] AS status, h.[Starting Date] AS starting_date, h.[Expiration Date] AS expiration_date, "
        f"h.[Next Invoice Date] AS next_invoice_date "
        f"FROM {_t('Service Contract Header')} h LEFT JOIN {_t('Customer')} c ON c.[No_] = h.[Customer No_] "
        f"WHERE h.[Contract Type] = 1 AND (:c = '' OR h.[Contract No_] = :c) AND ("
        f"(h.[Status] = 1 AND h.[Starting Date] <= :dt AND (h.[Expiration Date] < '1753-01-02' "
        f"OR h.[Expiration Date] >= :df)) "
        f"OR EXISTS (SELECT 1 FROM {sle} s WHERE s.[Service Contract No_] = h.[Contract No_] "
        f"AND s.[Entry Type] = 1 AND s.[Posting Date] >= :df AND s.[Posting Date] <= :dt) "
        f"OR EXISTS (SELECT 1 FROM {ts} d WHERE d.[Contract No_] = h.[Contract No_] "
        f"AND d.[Date] >= :df AND d.[Date] <= :dt)) ORDER BY h.[Annual Amount] DESC", p)}

    # How much of the time sheets can be tied to a contract at all (explains zero costs).
    coverage = erp.query(
        f"SELECT COUNT(*) AS lines, SUM(CASE WHEN d.[Contract No_] <> '' THEN 1 ELSE 0 END) AS with_contract, "
        f"COUNT(DISTINCT NULLIF(d.[Contract No_], '')) AS contracts FROM {ts} d "
        f"WHERE d.[Date] >= :df AND d.[Date] <= :dt", p)
    on_sheets = erp.query(
        f"SELECT TOP 10 d.[Contract No_] AS contract_no, COUNT(*) AS lines FROM {ts} d "
        f"WHERE d.[Contract No_] <> '' AND d.[Date] >= :df AND d.[Date] <= :dt "
        f"GROUP BY d.[Contract No_] ORDER BY COUNT(*) DESC", p)
    cov = _rows(coverage)[0] if coverage else {}
    time_sheets = {"lines_in_period": cov.get("lines") or 0,
                   "lines_with_a_contract_number": cov.get("with_contract") or 0,
                   "contracts_on_time_sheets": cov.get("contracts") or 0,
                   "most_used_contract_numbers": [r["contract_no"] for r in on_sheets]}

    labels = [f"{y:04d}-{m:02d}" for y, m in months]
    money = lambda v: round(float(v or 0), 2)
    contracts, totals = [], [{"month": lb, "revenue": 0.0, "staff_cost": 0.0, "profit": 0.0} for lb in labels]
    no_staff, part_costed = [], []
    for no in sorted(set(headers) | set(revenue) | set(costs)):
        h, rv, co = headers.get(no, {}), revenue.get(no, {}), costs.get(no, {})
        annual = float(h.get("annual_amount") or 0)
        period = h.get("invoice_period")
        monthly_billed = period == 0
        basis = "invoiced" if monthly_billed or annual <= 0 else "monthly contract value"
        starts, expires = _day(h.get("starting_date")), _day(h.get("expiration_date"))
        rows = []
        for i, (y, m) in enumerate(months):
            running = (h.get("status") == 1 and (starts is None or starts <= _month_end(y, m))
                       and (expires is None or expires >= dt.date(y, m, 1)))
            invoiced = money(rv.get(f"rev_{i}"))
            value = round(annual / 12, 2) if running and annual > 0 else 0.0
            revenue_used = invoiced if basis == "invoiced" else value
            cost = money(co.get(f"cost_{i}"))
            profit = round(revenue_used - cost, 2)
            rows.append({"month": labels[i], "revenue": revenue_used, "invoiced": invoiced,
                         "monthly_contract_value": value, "staff_cost": cost,
                         "staff_on_time_sheets": co.get(f"staff_{i}") or 0,
                         "staff_without_payroll": co.get(f"nopay_{i}") or 0,
                         "profit": profit,
                         "margin_percent": round(profit / revenue_used * 100, 1) if revenue_used else None})
        if not any(r["revenue"] or r["staff_cost"] for r in rows):
            continue   # nothing earned or spent in the period
        for t, r in zip(totals, rows):
            t["revenue"] += r["revenue"]
            t["staff_cost"] += r["staff_cost"]
            t["profit"] += r["profit"]
        entry = {"contract_no": no, "customer_no": h.get("customer_no"), "customer_name": h.get("customer_name"),
                 "billed": INVOICE_PERIOD.get(period, period) if h else "unknown",
                 "status": CONTRACT_STATUS.get(h.get("status"), h.get("status")) if h else "unknown",
                 "annual_amount": money(annual) if h else None,
                 "next_invoice_date": _clean(_day(h.get("next_invoice_date"))) if h else None,
                 "revenue_basis": basis, "months": rows}
        covers = sorted({str(v).strip() for v in (rv.get("covers_first"), rv.get("covers_last")) if v and str(v).strip()})
        if covers:
            entry["invoices_cover"] = covers   # the period the invoices were for, as the ERP records it
        gaps = [r["month"] for r in rows if not r["invoiced"]]
        due = _day(h.get("next_invoice_date"))
        # The contract's next invoice date is still on or before the end of a month that had no
        # invoice: that invoice was due and hasn't been posted (missed or late billing).
        missed = [r["month"] for (y, m), r in zip(months, rows)
                  if not r["invoiced"] and due and due <= _month_end(y, m) and h.get("status") == 1
                  and (expires is None or expires >= due)]
        if due and due < dt.date.today() and h.get("status") == 1 and (expires is None or expires >= due):
            entry["invoicing_overdue_since"] = _clean(due)
        if missed:
            entry["invoice_due_but_not_posted"] = missed
        if len(rows) > 1:
            first, last = rows[0]["profit"], rows[-1]["profit"]
            entry["profit_change"] = round(last - first, 2)
            if basis == "invoiced" and missed:
                entry["trend"] = "declined: an invoice that was due wasn't posted"
            elif basis == "invoiced" and gaps and len(gaps) < len(rows):
                # An invoice in one month and none in another is billing timing, not profit.
                entry["trend"] = "not comparable: invoiced in some months only"
                entry["months_without_invoice"] = gaps
            else:
                entry["trend"] = "declined" if last < first else "improved" if last > first else "no change"
        if not any(r["staff_on_time_sheets"] for r in rows):
            entry["note"] = "No staff on this contract's time sheets in the period, so no staff cost is counted."
            no_staff.append(no)
        elif any(r["staff_without_payroll"] for r in rows):
            entry["note"] = "Some staff on this contract have no payroll for a month, so the cost is understated."
            part_costed.append(no)
        contracts.append(entry)

    if len(months) > 1:
        contracts.sort(key=lambda c: (c.get("profit_change", 0), c["contract_no"]))   # biggest falls first
    else:
        contracts.sort(key=lambda c: -c["months"][0]["profit"])
    for t in totals:
        for k in ("revenue", "staff_cost", "profit"):
            t[k] = round(t[k], 2)
        t["margin_percent"] = round(t["profit"] / t["revenue"] * 100, 1) if t["revenue"] else None
    costed = any(m["staff_cost"] for c in contracts for m in c["months"])
    notes = [] if costed else [
        f"PROFIT CAN'T BE WORKED OUT FOR THIS PERIOD: no staff cost could be linked to any of these "
        f"contracts. Of {time_sheets['lines_in_period']} time-sheet lines in the period, "
        f"{time_sheets['lines_with_a_contract_number']} carry a contract number"
        + (f" (contracts on time sheets: {', '.join(time_sheets['most_used_contract_numbers'])})"
           if time_sheets["most_used_contract_numbers"] else "")
        + ". The figures below are revenue only, not profit."]
    notes += ["Staff cost is the payroll (gross pay plus employer contributions) of the people on each "
             "contract's time sheets, shared by their time on it. Other costs (equipment, transport, "
             "supervision, overheads) aren't in the ERP per contract and aren't included."]
    if no_staff:
        notes.append(f"{len(no_staff)} contract(s) have no staff on their time sheets in the period "
                     f"({', '.join(no_staff[:15])}), so their profit equals their revenue.")
    if part_costed:
        notes.append(f"{len(part_costed)} contract(s) have staff with months without payroll "
                     f"({', '.join(part_costed[:15])}), so their cost is understated.")
    if len(headers) >= 200 or len(revenue) >= 200 or len(costs) >= 200:
        notes.append("Only the 200 largest contracts were read; ask about one contract for the rest.")
    out = {"period": f"{start.isoformat()} to {end.isoformat()}", "months": labels,
           "contract_no": p["c"] or None, "profit_available": costed, "time_sheets": time_sheets,
           "contracts": contracts, "totals_per_month": totals,
           "declined": [c["contract_no"] for c in contracts if costed and c.get("trend") == "declined"],
           "not_comparable": [c["contract_no"] for c in contracts if str(c.get("trend", "")).startswith("not comparable")],
           "invoices_due_but_not_posted": [c["contract_no"] for c in contracts if c.get("invoice_due_but_not_posted")],
           "notes": notes}
    if not contracts:
        out["note"] = "No contract earned revenue or had staff costs in this period."
    return out


def staff_roster(date_from="", date_to="", group=""):
    """Staff rostered on service time sheets (Time Sheet Detail) for a date range: how many
    people, shifts and hours, per resource group and per day. Counts only, no names."""
    today = dt.date.today()
    start = _date_arg(date_from) or today
    end = _date_arg(date_to, end=True) or (start + dt.timedelta(days=6))
    if end < start:
        start, end = end, start
    end = min(end, start + dt.timedelta(days=92))
    params = {"df": start, "dt": end, "g": (group or "").strip().upper()}
    base = (f"FROM {_t('Time Sheet Detail')} d WHERE d.[Date] >= :df AND d.[Date] <= :dt "
            f"AND (:g = '' OR UPPER(d.[Resource Group]) = :g) ")
    totals = erp.query(
        f"SELECT COUNT(DISTINCT d.[Resource No_]) AS staff, {_flag('d.[Quantity] > 0')} AS shifts, "
        f"SUM(d.[Quantity]) AS hours {base}", params)
    per_group = erp.query(
        f"SELECT TOP 20 d.[Resource Group] AS resource_group, COUNT(DISTINCT d.[Resource No_]) AS staff, "
        f"SUM(d.[Quantity]) AS hours {base}GROUP BY d.[Resource Group] ORDER BY staff DESC", params)
    per_day = erp.query(
        f"SELECT TOP 31 CAST(d.[Date] AS date) AS day, COUNT(DISTINCT d.[Resource No_]) AS staff, "
        f"SUM(d.[Quantity]) AS hours {base}GROUP BY CAST(d.[Date] AS date) ORDER BY day", params)
    covered = erp.query(f"SELECT MIN([Date]) AS first_day, MAX([Date]) AS last_day "
                        f"FROM {_t('Time Sheet Detail')}")
    out = {"date_from": _clean(start), "date_to": _clean(end), "resource_group": params["g"] or None,
           **(_rows(totals)[0] if totals else {}), "per_group": _rows(per_group), "per_day": _rows(per_day),
           "roster_covers": _rows(covered)[0] if covered else {},
           "note": "Hours are the rostered (planned) hours. The time sheets don't record the site, "
                   "customer or contract, so staff can't be counted per site or contract."}
    if not (totals and totals[0]["staff"]):
        out["note"] = "Nobody is rostered in this period. " + out["note"]
    return out


# ------------------------------------------------- read any table (general tools)
# Besides the fixed lookups above, the model can read any table of the configured
# company: find tables, see their columns, and run its own read-only SELECT. Tables
# are written as {Table Name} and expanded to this company's [Company$Table], so a
# query can't reach other companies, other databases or system tables.
#
# Payroll, HR, bank and system tables, and private columns (ID and social security
# numbers, bank accounts, salaries, birth dates), are for admins only (ADMIN_EMAILS).
FULL_ACCESS = contextvars.ContextVar("erp_full_access", default=False)

_PRIVATE_TABLE = re.compile(r"payroll|employee|employment|deduction|institution|human resources|"
                            r"config_ package|integration record|change log|user setup|"
                            r"user time register|azure|power bi|bank", re.I)
_PRIVATE_COLUMN = re.compile(r"social security|national id|\bid no|id number|passport|\bpin\b|kra|"
                             r"bank account|bank branch|iban|swift|salary|basic pay|password|birth", re.I)
PRIVATE_MESSAGE = ("That's private HR, payroll or system data, which only admins can read. Tell the "
                   "user this and offer what you can show instead.")
QUERY_ROWS = 200
_tables_cache = {"at": 0.0, "company": None, "tables": []}


def _all_tables():
    """Every table of the company with its row count (cached for 10 minutes)."""
    company = current_app.config.get("ERP_COMPANY")
    now = time.monotonic()
    if _tables_cache["company"] != company or now - _tables_cache["at"] > 600:
        _tables_cache.update(at=now, company=company, tables=erp.company_tables(with_rows_only=False))
    return _tables_cache["tables"]


def _private(table):
    return bool(_PRIVATE_TABLE.search(table)) and not FULL_ACCESS.get()


def _table_named(name):
    """The company's table for a name the model gave (case and NAV spelling don't matter)."""
    want = erp.sql_name((name or "").strip()).lower()
    return next((t for t in _all_tables() if t["table"].lower() == want), None)


def list_tables(search=""):
    """Tables of the company that hold data, optionally only those whose name contains the words."""
    words = (search or "").lower().split()
    matches = [t for t in _all_tables() if t["row_count"] and all(w in t["table"].lower() for w in words)]
    shown = sorted((t for t in matches if not _private(t["table"])), key=lambda t: t["table"])
    hidden = len(matches) - len(shown)
    return {"tables": [{"table": t["table"], "rows": t["row_count"]} for t in shown[:QUERY_ROWS]],
            "count": len(shown),
            "note": (f"{hidden} private HR, payroll or system tables are hidden (admins only)."
                     if hidden else "")}


def describe_table(table):
    """A table's columns (names and types) and row count, to write a query on it."""
    t = _table_named(table)
    if not t:
        return {"error": f"There's no table called {table!r}. Use list_tables to find the right name."}
    if _private(t["table"]):
        return {"error": PRIVATE_MESSAGE}
    full = FULL_ACCESS.get()
    columns = [{"column": c["column_name"], "type": c["type"]} for c in erp.table_columns(t["table"])
               if c["column_name"] != "timestamp" and (full or not _PRIVATE_COLUMN.search(c["column_name"]))]
    return {"table": t["table"], "rows": t["row_count"], "columns": columns,
            "how_to_query": f"SELECT ... FROM {{{t['table']}}} WHERE ..."}


_PLACEHOLDER = re.compile(r"\{([^{}]{1,80})\}")
_FORBIDDEN = re.compile(r"\b(?:sys|information_schema|master|msdb|tempdb)\s*\.|\bdbo\b|\.\.|\$|@@|"
                        r"\bopen(?:rowset|datasource|query|xml|json)\b|\bxp_|\bsp_|\bwaitfor\b", re.I)
_SOURCE = re.compile(r"\b(?:from|join|apply)\s+(\S+)", re.I)
_CTE = re.compile(r"(?:\bwith|,)\s*(\w+)\s+as\s*\(", re.I)
_SQL_ERROR = re.compile(r"(?:\[[^\]]*\])*\s*([^\[\]]+?)\s*(?:\(\d+\)\s*)?(?:\(SQL\w+\))?$")


def _without_literals(sql):
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def run_query(sql):
    """Run one read-only SELECT the model wrote, with tables written as {Table Name}."""
    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        return {"error": "Write a SELECT query, with each table as {Table Name}."}
    literal_free = _without_literals(text)
    bare = re.sub(r"\[[^\]]*\]", "[x]", literal_free)        # [column names] can hold anything
    ctes = {m.group(1).lower() for m in _CTE.finditer(bare)}
    bad_source = any(not s.startswith(("{", "(")) and s.strip(",)").lower() not in ctes
                     for s in (m.group(1) for m in _SOURCE.finditer(bare)))
    if _FORBIDDEN.search(bare) or bad_source:
        return {"error": "Only this company's tables can be read: write every table as {Table Name} "
                         "(for example FROM {Service Ledger Entry} s), with no database, schema or "
                         "company prefix."}
    if not FULL_ACCESS.get() and _PRIVATE_COLUMN.search(literal_free):
        return {"error": PRIVATE_MESSAGE}
    used = []

    def expand(m):
        t = _table_named(m.group(1))
        if not t:
            raise LookupError(m.group(1))
        if _private(t["table"]):
            raise PermissionError(t["table"])
        used.append(t["table"])
        return erp.company_table(t["table"])

    try:
        final = _PLACEHOLDER.sub(expand, text)
    except LookupError as exc:
        return {"error": f"There's no table called {exc.args[0]!r}. Use list_tables to find it."}
    except PermissionError:
        return {"error": PRIVATE_MESSAGE}
    if not used:
        return {"error": "Name at least one table, written as {Table Name}."}
    try:
        rows = erp.query(final, limit=QUERY_ROWS)
    except erp.UnsafeQuery:
        return {"error": "Only a single read-only SELECT is allowed."}
    except erp.ERPUnreachable:
        raise
    except Exception as exc:   # a mistake in the query: give the database's message back
        orig = str(getattr(exc, "orig", exc)).strip().splitlines()[0]
        m = _SQL_ERROR.search(orig)
        return {"error": f"The query failed: {(m.group(1) if m else orig)[:300]}. Fix it and try again."}
    full, out, dropped = FULL_ACCESS.get(), [], set()
    for r in rows:
        row = {}
        for k, v in r.items():
            if isinstance(v, (bytes, bytearray, memoryview)):
                continue
            if not full and _PRIVATE_COLUMN.search(k):
                dropped.add(k)
                continue
            v = _clean(v)
            row[k] = v[:300] + "..." if isinstance(v, str) and len(v) > 300 else v
        out.append(row)
    notes = []
    if len(out) >= QUERY_ROWS:
        notes.append(f"Only the first {QUERY_ROWS} rows came back: use GROUP BY, totals or filters "
                     f"to cover everything.")
    if dropped:
        notes.append("Private columns were left out: " + ", ".join(sorted(dropped)) + ".")
    return {"tables": used, "row_count": len(out), "rows": out, "note": " ".join(notes)}


# --------------------------------------------------- what the model is told
_STR = {"type": "string"}
LOOKUPS = {
    "find_customers": (find_customers, "Find customers by customer number or (part of) their name. "
                       "Returns number, name, city, salesperson, payment terms, blocked status and "
                       "how many service items they have.",
                       {"query": dict(_STR, description="Customer number or part of the name")}, ["query"]),
    "customer_services": (customer_services, "List a customer's service items (guard posts, alarm "
                          "services, cash in transit and other services) with totals per service group. "
                          "Needs the customer number (use find_customers first if you only have a name).",
                          {"customer_no": dict(_STR, description="Customer number, e.g. C00123"),
                           "group": dict(_STR, description="Optional service item group code, e.g. GDS or ALM")},
                          ["customer_no"]),
    "service_item": (service_item, "Look up one service item by its number (with its recent change "
                     "history), or find service items whose description contains the text "
                     "(e.g. 'Kisumu ATM').",
                     {"number_or_text": dict(_STR, description="Service item number or description text")},
                     ["number_or_text"]),
    "service_summary": (service_summary, "Count service items per service group (and per status), "
                        "optionally for one group by code or name (e.g. 'alarm', 'CIT').",
                        {"group": dict(_STR, description="Optional group code or name; empty for all")}, []),
    "find_contracts": (find_contracts, "Find service contracts by contract number, customer number or "
                       "description: type, status, start/expiry dates, next invoice date and period.",
                       {"query": dict(_STR, description="Contract number, customer number or description text")},
                       ["query"]),
    "contract_summary": (contract_summary, "Count service contracts: how many are active (signed, "
                         "started, not expired), signed, not signed, cancelled, expiring within 60 days, "
                         "have an invoice due within the next 30 days, or have an overdue next "
                         "invoice date (in the past), plus the yearly value of active "
                         "contracts. Also lists the contracts in one of those groups. Use it for any "
                         "question about how many contracts there are or which are active.",
                         {"show": dict(_STR, description="Which contracts to list: active (default), "
                                       "signed, not signed, cancelled, expiring, invoice due, "
                                       "invoice overdue, or all")},
                         []),
    "contract_details": (contract_details, "Everything about ONE contract by its number: customer, "
                         "contact (name, phone, email), bill-to customer, salesperson, dates (start, "
                         "first service, expiry, suspension, termination, last and next invoice, price "
                         "updates), invoicing (period, amount per period, annual amount, prepaid), "
                         "cancel reason, periods, insurance and property fields, plus its LINES: the "
                         "service items it covers with quantity, price, discount, line amount, cost, "
                         "profit and service dates. Use for detailed questions about a contract.",
                         {"contract_no": dict(_STR, description="Contract number, e.g. SC00123")},
                         ["contract_no"]),
    "blocked_customers": (blocked_customers, "How many customers are blocked, and which ones.", {}, []),
    "rank_customers": (rank_customers, "Top customers ranked by number of service items (optionally "
                       "within one service group, e.g. alarms), by number of active contracts, or by "
                       "yearly value of active contracts.",
                       {"by": dict(_STR, description="services (default), contracts, or contract_value"),
                        "group": dict(_STR, description="Optional service group code or name, for by=services"),
                        "limit": dict(_STR, description="How many customers, 1-25 (default 10)")}, []),
    "customer_breakdown": (customer_breakdown, "How customers and their service items are spread by city, "
                           "salesperson, payment terms, responsibility center (branch) or blocked status.",
                           {"by": dict(_STR, description="city (default), salesperson, payment_terms, "
                                       "responsibility_center, or blocked"),
                            "limit": dict(_STR, description="How many groups to list, 1-40 (default 15)")}, []),
    "services_at_location": (services_at_location, "Service items whose description mentions a place, "
                             "site or keyword (e.g. Kisumu, Mombasa, ATM, a branch name), with totals per "
                             "service group and per customer. Use for 'how many guards in X' questions.",
                             {"place": dict(_STR, description="Place, site or keyword to look for"),
                              "group": dict(_STR, description="Optional service group code or name")},
                             ["place"]),
    "recent_service_changes": (recent_service_changes, "What changed on service items in the last N days "
                               "(from the change log), optionally for one customer: totals, changes per "
                               "day and the most-changed items.",
                               {"days": dict(_STR, description="Number of days back, 1-90 (default 7)"),
                                "customer_no": dict(_STR, description="Optional customer number")}, []),
    "customers_without_active_contract": (customers_without_active_contract, "Customers that have service "
                                          "items but no active contract, biggest first (a follow-up list).",
                                          {"min_services": dict(_STR, description="Only customers with at "
                                                                "least this many service items (default 1)"),
                                           "limit": dict(_STR, description="How many to list, 1-40")}, []),
    "contract_trend": (contract_trend, "Contracts started per month over the last N months, with how many "
                       "are signed and their yearly value (for growth or trend questions).",
                       {"months": dict(_STR, description="Number of months back, 1-36 (default 12)")}, []),
    "contract_billing": (contract_billing, "What was invoiced on service contracts (posted contract "
                         "invoices): total amount and number of invoices for one contract, one customer "
                         "or all contracts, optionally between two dates; per month; every contract and "
                         "every customer by amount invoiced; each contract per month (to compare periods); "
                         "and the invoices themselves. Leave the dates empty for all time. Use it for billing, invoiced "
                         "revenue and 'how much did we bill' questions.",
                         {"contract_no": dict(_STR, description="Optional contract number, e.g. SC00123"),
                          "customer_no": dict(_STR, description="Optional customer number, e.g. C00123"),
                          "date_from": dict(_STR, description="Optional first day, YYYY-MM-DD (or YYYY-MM)"),
                          "date_to": dict(_STR, description="Optional last day, YYYY-MM-DD (or YYYY-MM)")},
                         []),
    "contract_profitability": (contract_profitability, "ADMINS ONLY (reads payroll). Profitability "
                               "of service contracts month by month: revenue (monthly contract value, or "
                               "what was invoiced for monthly-billed contracts), staff cost (payroll of the "
                               "staff on each contract's time sheets) and profit, for every contract or "
                               "one, with each contract's change from the first to the last month and the "
                               "contracts whose profit declined. Use it for profit, margin, profitability "
                               "and 'is this contract making money' questions, and to compare months.",
                               {"contract_no": dict(_STR, description="Optional contract number, e.g. SC00123; "
                                                    "empty for every contract"),
                                "date_from": dict(_STR, description="First day or month, YYYY-MM-DD or YYYY-MM "
                                                  "(default: two months before date_to)"),
                                "date_to": dict(_STR, description="Last day or month, YYYY-MM-DD or YYYY-MM "
                                                "(default today)")}, []),
    "staff_roster": (staff_roster, "How many staff (guards) are rostered on the service time sheets "
                     "for a date range, with shifts and planned hours, per resource group and per day. "
                     "Defaults to the 7 days from today. Counts only; it can't tell the site, customer "
                     "or contract.",
                     {"date_from": dict(_STR, description="First day, YYYY-MM-DD (default today)"),
                      "date_to": dict(_STR, description="Last day, YYYY-MM-DD (default 6 days later)"),
                      "group": dict(_STR, description="Optional resource group code, as the lookup returns it")}, []),
    "list_tables": (list_tables, "List the company's ERP tables that hold data, with row counts, "
                    "optionally only those whose name contains some words (e.g. 'service', 'contract', "
                    "'resource', 'item'). Use it to find where data is kept when no other lookup fits.",
                    {"search": dict(_STR, description="Optional words the table name must contain")}, []),
    "describe_table": (describe_table, "The columns (names and types) and row count of one ERP table, "
                       "before writing a query on it.",
                       {"table": dict(_STR, description="Table name as list_tables shows it")}, ["table"]),
    "run_query": (run_query, "Run one read-only SQL Server SELECT on the company's ERP tables, for "
                  "questions no other lookup answers, or to get complete lists and totals. Write each "
                  "table as {Table Name} (e.g. SELECT [No_], [Name] FROM {Customer} WHERE [City] = "
                  "'KISUMU'), and columns in [brackets] exactly as describe_table shows them. Prefer "
                  "COUNT/SUM/GROUP BY over long lists; at most 200 rows come back.",
                  {"sql": dict(_STR, description="One SELECT statement, tables as {Table Name}")}, ["sql"]),
    "data_quality": (data_quality, "Gaps in the ERP data: service items without a group, customer or "
                     "serial number, or never serviced; customers without city or salesperson; contracts "
                     "not signed or missing a customer, description or next invoice date; and active "
                     "contracts that have never been invoiced (missing revenue). Use it for questions "
                     "about missing, incomplete or inaccurate data.", {}, []),
}


# Example questions and the lookups that answer them. They're shown to the model so
# it picks the right lookups (and combines them for harder questions), and the tests
# check every lookup named here exists. Numbers like C00123 are placeholders.
EXAMPLE_QUESTIONS = [
    # single facts
    ("Who is customer C00123?", ["find_customers"]),
    ("Find customers with BANK in their name", ["find_customers"]),
    ("What services does C00123 have?", ["customer_services"]),
    ("Show service item SIT0001 and what changed on it", ["service_item"]),
    ("When is contract SC00123 next invoiced?", ["find_contracts"]),
    ("Which service items does contract SC00123 cover, and at what price each?", ["contract_details"]),
    ("Who is the contact for SC00123, and when was it last invoiced?", ["contract_details"]),
    # counts and totals
    ("How many alarm services do we have?", ["service_summary"]),
    ("How many active contracts do we have, and what are they worth a year?", ["contract_summary"]),
    ("Which contract invoices are overdue?", ["contract_summary"]),
    ("How many customers are blocked, and who are they?", ["blocked_customers"]),
    # rankings and comparisons
    ("Who are our top 5 customers by number of guard posts?", ["rank_customers"]),
    ("Which customers bring in the most contract value?", ["rank_customers"]),
    ("Which customer has the most alarm services?", ["rank_customers"]),
    ("Compare cash-in-transit and alarm services: how many of each, and for how many customers?",
     ["service_summary"]),
    # breakdowns
    ("Which towns do most of our customers come from?", ["customer_breakdown"]),
    ("How many customers does each salesperson handle?", ["customer_breakdown"]),
    ("Which branch (responsibility center) has the most customers?", ["customer_breakdown"]),
    # places and sites
    ("How many guards do we have in Kisumu?", ["services_at_location"]),
    ("Which customers have ATM guards in Eldoret?", ["services_at_location"]),
    # change history and trends
    ("What changed on service items this week?", ["recent_service_changes"]),
    ("Has anything changed on C00123's services in the last 30 days?", ["recent_service_changes"]),
    ("How many contracts did we start each month this year?", ["contract_trend"]),
    # billing and roster
    ("How much have we invoiced on contract SC00123?", ["contract_billing"]),
    ("What did we bill on contracts each month this year?", ["contract_billing"]),
    ("Which contracts brought in the most invoiced revenue?", ["contract_billing"]),
    ("Compare the profitability of all service contracts between June and July 2026",
     ["contract_profitability"]),
    ("Is contract SC00123 making money?", ["contract_profitability"]),
    ("Rank our customers by revenue", ["contract_billing"]),
    ("Compare what we billed in June and July, per contract",
     ["contract_billing", "contract_billing"]),
    ("Show customer C00123's contract invoices since January", ["contract_billing"]),
    ("How many guards are rostered next week, and for how many hours?", ["staff_roster"]),
    # follow-ups and data gaps
    ("Which customers have services but no active contract?", ["customers_without_active_contract"]),
    ("How complete is our ERP data? What's missing?", ["data_quality"]),
    ("Which contracts have missing revenue or other gaps that affect our reports?", ["data_quality"]),
    # combined (several lookups)
    ("Do our top 3 customers by services all have active contracts?",
     ["rank_customers", "find_contracts"]),
    ("Customer C00123: what services do they have, and are they covered by a signed contract?",
     ["customer_services", "find_contracts"]),
    ("Of the customers in Mombasa, which have alarm services?", ["services_at_location"]),
    ("Is contract SC00123 active, and how much has it been invoiced so far?",
     ["find_contracts", "contract_billing"]),
]


# Which lookups each answer mode may use. Service mode covers the service data (service
# items, contracts, change history) and customers; Sales mode only customers. General
# mode never looks anything up.
SALES_LOOKUPS = {"find_customers", "blocked_customers", "customer_breakdown", "rank_customers",
                 "customers_without_active_contract"}
GENERAL_TOOLS = {"list_tables", "describe_table", "run_query"}   # both modes, any table


def lookups_for(mode):
    if mode == "service":
        return set(LOOKUPS)
    if mode == "sales":
        return set(SALES_LOOKUPS) | GENERAL_TOOLS
    return set()


def not_in_this_mode(name, mode):
    """What the model gets back if it asks for a lookup that belongs to another mode."""
    return {"error": f"{name} isn't available in {mode.title()} mode. Tell the user that "
                     f"this is a Service question and to choose Service at the top of the chat."}


def gemini_tool(mode="service"):
    from google.genai import types
    allowed = lookups_for(mode)
    return types.Tool(function_declarations=[
        types.FunctionDeclaration(
            name=name, description=desc,
            parameters_json_schema={"type": "object", "properties": props, "required": required})
        for name, (_fn, desc, props, required) in LOOKUPS.items() if name in allowed])


def run_lookup(name, args):
    """Run one lookup the model asked for; errors come back as a message, never raise."""
    entry = LOOKUPS.get(name)
    if entry is None:
        return {"error": f"Unknown lookup {name}"}
    fn, _desc, props, _required = entry
    kwargs = {k: str(v) for k, v in (args or {}).items() if k in props}
    log.info("ERP lookup %s(%s)", name, kwargs)
    try:
        return fn(**kwargs)
    except TypeError as exc:
        return {"error": f"Bad arguments for {name}: {exc}"}
    except erp.ERPUnreachable as exc:   # quick, expected failure: no traceback needed
        log.error("ERP lookup %s failed: %s", name, exc)
        return {"error": "The ERP server isn't answering right now (network or firewall). "
                         "Ask the user to try again in a minute."}
    except Exception as exc:   # network, timeout, permissions: tell the model, don't crash
        log.exception("ERP lookup %s failed", name)
        return {"error": f"The ERP database couldn't be reached right now ({type(exc).__name__})."}


def instructions(app=None, mode="service", full_access=False):
    company = (app or current_app).config.get("ERP_COMPANY", "")
    allowed = lookups_for(mode)
    examples = "\n".join(f"- {q} -> {' + '.join(names)}" for q, names in EXAMPLE_QUESTIONS
                         if set(names) <= allowed)
    if mode == "sales":
        scope = (f"Live ERP data: you can look up the company's customers in Dynamics NAV (company "
                 f"{company}) with the provided functions: finding customers, blocked customers, "
                 f"customer rankings and breakdowns (by city, salesperson, branch), and customers "
                 f"without an active contract, and with the general tools any other customer or sales "
                 f"table. This company's ERP data has no quotations, sales orders or sales invoices, "
                 f"so say so if asked for them. Service items, guard posts, alarms, service contracts "
                 f"and contract billing belong to Service mode: if asked about them, say it's a "
                 f"Service question and to choose Service at the top of the chat.")
    else:
        scope = (f"Live ERP data: you can look up the company's Dynamics NAV data (company {company}) "
                 f"with the provided functions: customers, their service items (guard posts, alarm "
                 f"services, cash in transit and other services), single service items and their "
                 f"change history, totals per service group, service contracts (single ones, and "
                 f"totals such as how many are active), blocked customers, customer rankings and "
                 f"breakdowns (by city, salesperson, branch), service items at a place or site, "
                 f"recent changes, contract trends, customers without an active contract, gaps "
                 f"in the data, what was invoiced on contracts (billing per contract, customer or "
                 f"month), and how many staff are rostered on the service time sheets.")
    access = ("(For you, not to repeat: the person you're talking to is an admin, so they may see "
              "payroll, HR, bank and system tables and private columns; answer those questions with the "
              "tools, for example payroll totals from {Payroll Transaction Ledger}, where earnings have "
              "codes starting with E and deductions with D.)"
              if full_access else
              "(For you, not to repeat: the person you're talking to isn't an admin, so payroll, HR, bank "
              "and system tables and private columns are closed to them. If they ask for those, tell them "
              "in your own words that only admins can see that data, and offer what you can show.)")
    return f"""

Today is {dt.date.today().isoformat()}; work out dates like "this year" or "next week" from it.
{scope}
Any question about the company's own records in the ERP, whatever table they're in (HR and
payroll too), belongs in this mode: look it up, never send it to General.
{access} Use a lookup whenever the user asks about a specific
customer, service, contract, a count, a ranking or a comparison; never guess or invent ERP
data. For harder questions, call several lookups (in the same turn when they don't depend
on each other) and combine the results; do the arithmetic (totals, differences,
percentages) yourself from the numbers returned. If a question is ambiguous, answer the
most likely reading and say which one you used.

Reading any table: besides the specific lookups, list_tables, describe_table and run_query
read any other table of this company. Prefer a specific lookup when one fits (it already
uses the right business rules, such as what counts as an active contract). Otherwise, or
to get a complete list or total, find the table with list_tables, read its columns with
describe_table, then run_query with each table written as {{Table Name}} and columns in
[brackets] exactly as described. Notes for writing queries: NAV's empty date is
1753-01-01; option fields are numbers (0, 1, 2...); in the Service Ledger Entry, [Entry
Type] 1 is a sale and sale amounts are stored negative. If a query fails, read the error,
fix the query and try again. Never stop at "I can't see that" without checking the tables.

Be complete. Include every row a lookup returned unless the user asked for a top N; never
leave out items, and never shorten a list without saying how many there are in total. If
a "note" says a list was cut short, say so and give the full count. Answer every part of
the question, in the order asked; for each part you can't answer, say which part and why.

Answer what you can, straight away. Run the lookups for the parts you can answer and show
those results in this reply; don't ask "would you like to see...?" first.

Periods: say which period every figure covers (lookups return it, e.g. "period"). If the
user didn't give a period, don't add one: use all the data and say so. To compare periods
(for example June and July), show each contract's or customer's figure in each period and
the change, and point out the ones that went down.

Profitability: answer the question exactly as asked, from contract_profitability. When
comparing months, give each contract's revenue, staff cost and profit in each month and the
change, list the contracts whose profit declined first (highlighted, biggest fall first),
then the rest, then the totals per month. Say in one line what the figures cover: revenue is
the monthly contract value (or what was invoiced, for monthly-billed contracts) and cost is
the pay of the staff on each contract's time sheets; other costs aren't included. Name the
contracts the lookup's notes flag (no staff on time sheets, staff without payroll), because
their profit is overstated. If profit_available is false, no staff cost could be linked:
say first, plainly, that profitability can't be worked out for this period and why (quote
the time-sheet counts from the notes), then show revenue per month and call it revenue,
never profit, and don't say any contract's profitability declined. A contract whose trend
is "not comparable" was invoiced in some months only: say which months had an invoice,
what period the invoice covered (invoices_cover) and how it's billed, and don't call it a
decline. A contract in invoices_due_but_not_posted is different: its next invoice date is on
or before the end of a month with no invoice, so that invoice was due and wasn't posted.
Highlight it as a real drop in billing (missed or late invoicing), with the next invoice
date and invoicing_overdue_since. Never say an invoice "wasn't due" in a month that ends
on or after the contract's next invoice date.

Billing comparisons: a month with no invoice on a contract billed every two months,
quarterly, half-yearly or yearly isn't a decline: say it wasn't due, using the contract's
billing cycle and next invoice date from the lookup. If the next invoice date is on or
before the end of that month, the invoice was due and is missing: call that out as missed
or late invoicing (invoicing_overdue_since), never as "not due".

Reports and recommendations: build them from the ERP figures you looked up (for example
contracts and customers by amount invoiced, highest and lowest, and gaps in the data), and
base each recommendation on those figures. Don't recommend reports or features you can't
see, and don't offer to escalate to a support team.

"Revenue", "income" or "how much did we bill" means what was invoiced (contract_billing);
use the yearly contract value (annual amount) only when the user asks for contract value,
or as an extra column you clearly label.

Report every date, amount and status exactly as a lookup returned it, with its own label.
Never present the period the user asked about as a contract's dates: a contract's start,
end and invoice dates come only from contract_details or find_contracts.

Private data: payroll, HR, bank and system tables, and private columns (ID and social
security numbers, bank accounts, salaries, birth dates), can only be read by admins. If a
tool says something is private, tell the user only admins can see it. Contract
profitability (profit, margin, "is it making money", comparing months) comes from
contract_profitability, which only admins can use: if it says it's private, say only admins
can see profitability and show what was invoiced (contract_billing) instead.
Say briefly that the figures come from the ERP. If a lookup finds nothing or fails, say so
plainly. Customer numbers look like the "number" values the lookups return. Amounts are in
the company's own currency: write them as plain numbers with thousands separators, never
with a $ or any other currency sign.

Examples of questions and the lookups that answer them:
{examples}"""
