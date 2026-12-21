SAMPLE_PRS = [
    {
        "key": "critical-sqli-secret",
        "title": "feat(billing): add invoice lookup endpoint",
        "description": "Contains an f-string SQL query and a hardcoded OpenAI API key.",
        "expected_outcome": "Triggers Security Agent critical finding and HITL interrupt()",
        "diff_text": """diff --git a/backend/app/billing.py b/backend/app/billing.py
--- a/backend/app/billing.py
+++ b/backend/app/billing.py
@@ -1,6 +1,12 @@
+import os
+
+OPENAI_TOKEN = "sk-proj-99887766554433221100AABBCCDDEEFF"
+
+def fetch_invoice(db, invoice_id):
+    query = f"SELECT * FROM invoices WHERE id = {invoice_id}"
+    return db.execute(query).fetchone()
""",
    },
    {
        "key": "perf-n-plus-one",
        "title": "perf(orders): load customer names for dashboard",
        "description": "No critical security holes, but introduces N+1 queries and blocking requests.get in async handler.",
        "expected_outcome": "Auto-approved low/medium Performance & Style notes from ChromaDB rules",
        "diff_text": """diff --git a/backend/app/orders.py b/backend/app/orders.py
--- a/backend/app/orders.py
+++ b/backend/app/orders.py
@@ -12,6 +12,15 @@
+import requests
+
+async def list_orders_with_users(db, order_ids):
+    results = []
+    for oid in order_ids:
+        order = db.query(Order).filter(Order.id == oid).first()
+        profile = requests.get(f"https://internal.service/users/{order.user_id}")
+        results.append({"order": order.id, "user": profile.json()})
+    return results
""",
    },
    {
        "key": "clean-refactor",
        "title": "refactor(utils): extract pagination helper with typing",
        "description": "Clean, typed pure helper function with docstring and safe defaults.",
        "expected_outcome": "Completes cleanly with minimal or zero warnings",
        "diff_text": """diff --git a/backend/app/pagination.py b/backend/app/pagination.py
--- a/backend/app/pagination.py
+++ b/backend/app/pagination.py
@@ -1,0 +1,14 @@
+from dataclasses import dataclass
+
+
+@dataclass(frozen=True)
+class PageWindow:
+    \"\"\"Validated offset/limit window for paginated list queries.\"\"\"
+
+    offset: int
+    limit: int
+
+
+def build_page_window(page: int = 1, page_size: int = 20) -> PageWindow:
+    \"\"\"Convert 1-indexed page parameters into a bounded offset/limit window.\"\"\"
+    safe_page = max(1, page)
+    safe_size = min(max(1, page_size), 100)
+    return PageWindow(offset=(safe_page - 1) * safe_size, limit=safe_size)
""",
    },
]
