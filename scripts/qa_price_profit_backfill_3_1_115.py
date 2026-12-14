"""Re-runnable repro for 3.1.115 price / profit / cost-backfill audit.

Runs on a throwaway QA database only. Usage:
  QT_QPA_PLATFORM=offscreen venv311/bin/python scripts/qa_price_profit_backfill_3_1_115.py
"""
import json, os, sys, tempfile
from datetime import date
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp(prefix="mbt-qa-115-")
os.environ.update({"MBT_DATA_ROOT": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp, "PROGRAMDATA": tmp, "MBT_TEST_INSTANCE": "1", "MBT_TEST_ALLOW_UNACTIVATED_WRITES": "1", "MBT_TEST_BCRYPT_ROUNDS": "4", "MBT_TEST_PIN_ITERATIONS": "1000"})
DB = os.path.join(tmp, "shop.db")
for p in (patch("mbt_paths.get_db_path", return_value=DB), patch("desktop.utils.api_client.get_db_path", return_value=DB)):
    p.start()
import desktop.utils.api_client as ac
ac._SCHEMA_READY = False
db = ac._db()
TABS = '["dashboard","sales","receipts","consumption","inventory","reports"]'
for name, role in (("owner", "superadmin"), ("mercy", "cashier")):
    db.execute("INSERT INTO users (username,password_hash,role,full_name,is_active,tab_permissions) VALUES (?,?,?,?,1,?)",
               (name, ac._hash_pw(name + "-pass"), role, name.title(), TABS))
db.commit()
ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
from desktop.utils.capability_modes import apply_mode_change
g, d, m = [], [], {}
for action, mode in (("inventory.view", "direct"), ("inventory.direct_price", "direct"), ("inventory.edit_info", "request")):
    out = apply_mode_change("cashier", g, d, m, action, mode)
    g, d, m = out["permission_grants"], out["permission_denials"], out["permission_modes"]
db.execute("UPDATE users SET permission_grants=?, permission_denials=?, permission_modes=? WHERE id=?",
           (json.dumps(g), json.dumps(d), json.dumps(m), ids["mercy"]))
db.commit(); db.close()

def api(name):
    a = ac.APIClient(); a._user_id = ids[name]; a._username = name
    a._role = "superadmin" if name == "owner" else "cashier"
    return a
owner, mercy = api("owner"), api("mercy")
import backend.app as appmod
appmod.DB_PATH = DB
client = appmod.app.test_client()
def login(u):
    r = client.post("/api/auth/login", json={"username": u, "password": u + "-pass"})
    return {"Authorization": "Bearer " + r.get_json()["token"]}
H_OWNER, H_MERCY = login("owner"), login("mercy")
today = date.today().isoformat()
out = {}
def q(sql, *a):
    c = ac._db()
    try:
        return [dict(r) for r in c.execute(sql, a).fetchall()]
    finally:
        c.close()
def fin():
    from desktop.utils.financials import compute_financials
    c = ac._db()
    try:
        f = compute_financials(c, today, today)
    finally:
        c.close()
    return {k: f.get(k) for k in ("net_sales", "cogs", "gross_profit", "uncosted_sales", "uncosted_lines")}
def issues():
    from desktop.utils.business_issues import scan, list_issues
    c = ac._db()
    try:
        scan(c, "qa")
        return sorted((i["rule_code"], i["title"]) for i in list_issues(c, {"role": "superadmin", "username": "owner"}, "open"))
    finally:
        c.close()
def sell(a, pid, qty, price, token, method="Cash"):
    total = round(qty * price, 2)
    return a.create_sale({"items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
                          "subtotal": total, "discount": 0, "tax": 0, "total": total,
                          "payment_method": method, "amount_paid": total, "client_token": token})
def web_sell(h, pid, qty, price, token):
    total = round(qty * price, 2)
    r = client.post("/api/sales", headers=h, json={"items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
                    "subtotal": total, "discount": 0, "tax": 0, "total": total, "payment_method": "cash",
                    "amount_paid": total, "client_token": token})
    return r.status_code, r.get_json()

# ---------- A. cashier selling-price edit ----------
sup = owner.create_supplier({"name": "QA Supplier", "phone": "0700000000"})
sup_id = sup.get("id") or sup.get("supplier_id")
dap = owner.receive_delivery(sup_id, [{"product_id": None, "new_product": {"name": "DAP 50kg", "unit": "pcs"},
                             "quantity": 5, "unit_cost": 3000, "sell_price": 3500}], client_token="dap-1")
out["A_new_product_delivery"] = {k: dap.get(k) for k in ("success", "error")}
dap_id = q("SELECT id FROM products WHERE name='DAP 50kg'")[0]["id"]
owner.receive_delivery(sup_id, [{"product_id": dap_id, "quantity": 5, "unit_cost": 3100}], client_token="dap-2")
out["A_batches_before"] = q("SELECT id, remaining_qty, unit_cost, sell_price FROM cost_layers WHERE product_id=?", dap_id)
out["A_card_before"] = q("SELECT price, cost_price, stock FROM products WHERE id=?", dap_id)
r = client.put(f"/api/products/{dap_id}", headers=H_MERCY, json={"price": 3700})
out["A_mercy_web_price_edit"] = (r.status_code, r.get_json())
r = client.put(f"/api/products/{dap_id}", headers=H_MERCY, json={"price": 3700, "name": "DAP renamed"})
out["A_mercy_web_price_plus_name"] = (r.status_code, r.get_json())
out["A_card_after"] = q("SELECT name, price FROM products WHERE id=?", dap_id)
out["A_batches_after"] = q("SELECT id, remaining_qty, sell_price FROM cost_layers WHERE product_id=?", dap_id)
out["A_quote_7"] = mercy.quote_product_sale(dap_id, 7)
s = sell(mercy, dap_id, 2, 3700, "dap-sale-1")
out["A_till_sale_new_price"] = {k: s.get(k) for k in ("success", "error", "code", "sale_id", "total")}
code, body = web_sell(H_MERCY, dap_id, 2, 3700, "dap-sale-web")
out["A_web_sale_new_price"] = (code, {k: (body or {}).get(k) for k in ("success", "error", "code", "sale_id")})
out["A_price_audit"] = q("SELECT username, action, details FROM audit_log WHERE details LIKE ? ORDER BY id", f"%pid={dap_id}%")

# ---------- B. missing cost then fixing it ----------
rice = owner.create_product({"name": "Rice loose", "sku": "RICE", "price": 150, "stock": 20, "unit": "kg", "allow_decimal_qty": 1})
rice_id = rice["id"]
oil = owner.create_product({"name": "Oil 1L", "sku": "OIL", "price": 300, "cost_price": 0, "stock": 6, "unit": "pcs"})
oil_id = oil["id"]
salt = owner.create_product({"name": "Salt", "sku": "SALT", "price": 50, "cost_price": 30, "stock": 10})
salt_id = salt["id"]
out["B_layers_created"] = q("SELECT product_id, remaining_qty, unit_cost FROM cost_layers WHERE product_id IN (?,?,?)", rice_id, oil_id, salt_id)
s1 = sell(owner, rice_id, 2.5, 150, "rice-1")
s2 = sell(mercy, rice_id, 1.5, 150, "rice-2")
code, w1 = web_sell(H_MERCY, rice_id, 1, 150, "rice-web")
s3 = sell(owner, oil_id, 2, 300, "oil-1")
s4 = sell(owner, salt_id, 2, 50, "salt-1")
mixed = owner.create_sale({"items": [{"product_id": rice_id, "quantity": 2, "unit_price": 150},
                                      {"product_id": salt_id, "quantity": 1, "unit_price": 50}],
                           "subtotal": 350, "discount": 0, "tax": 0, "total": 350, "payment_method": "Cash",
                           "amount_paid": 350, "client_token": "mixed"})
out["B_sales"] = [x.get("success") for x in (s1, s2, s3, s4, mixed)] + [code]
out["B_fin_before"] = fin()
out["B_issues_before"] = issues()
out["B_rice_lines_before"] = q("SELECT sale_id, quantity, total, unit_cost, costed_qty, line_cost FROM sale_items WHERE product_id=? ORDER BY id", rice_id)
r = client.get(f"/api/reports/summary?start={today}&end={today}", headers=H_OWNER)
out["B_web_summary_before"] = {k: r.get_json()["summary"].get(k) for k in ("gross_profit", "cogs", "uncosted_revenue", "uncosted_lines")}
# Owner fixes it the way a shop owner would: types the buying price on the product card.
fix = client.put(f"/api/products/{rice_id}", headers=H_OWNER, json={"cost_price": 100})
out["B_fix_rice_web"] = (fix.status_code, fix.get_json())
fix2 = owner.update_product(oil_id, {"cost_price": 200})
out["B_fix_oil_till"] = fix2
out["B_fin_after"] = fin()
out["B_issues_after"] = issues()
out["B_rice_lines_after"] = q("SELECT sale_id, quantity, total, unit_cost, costed_qty, line_cost FROM sale_items WHERE product_id=? ORDER BY id", rice_id)
out["B_layers_after"] = q("SELECT product_id, source_type, original_qty, remaining_qty, unit_cost FROM cost_layers WHERE product_id IN (?,?)", rice_id, oil_id)
out["B_stock_after"] = q("SELECT name, stock, cost_price FROM products WHERE id IN (?,?)", rice_id, oil_id)
s5 = sell(owner, rice_id, 1, 150, "rice-after")
out["B_new_sale_after_fix_cost"] = q("SELECT unit_cost, line_cost FROM sale_items WHERE sale_id=?", s5.get("sale_id"))
out["B_fin_after_new_sale"] = fin()
r = client.get(f"/api/reports/summary?start={today}&end={today}", headers=H_OWNER)
out["B_web_summary_after"] = {k: r.get_json()["summary"].get(k) for k in ("gross_profit", "cogs", "uncosted_revenue", "uncosted_lines")}
print(json.dumps(out, indent=1, default=str))
