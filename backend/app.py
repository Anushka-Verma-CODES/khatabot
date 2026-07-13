import os
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from datetime import datetime
from pydantic import BaseModel
try:
    from . import db
    from . import messaging
except ImportError:
    import db
    import messaging

load_dotenv()

app = FastAPI(title="KhataBot")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DEFAULT_CREDIT_LIMIT = int(os.environ.get("DEFAULT_CREDIT_LIMIT_RS", 2000))

@app.on_event("startup")
def startup():
    db.init_db()

# ─── API: customers ──────────────────────────────────────────────────────────

class ActivityIn(BaseModel):
    notes: str

class CustomerIn(BaseModel):
    name: str
    phone: str
    channel: str = "whatsapp"
    credit_limit_rupees: float = 2000.0
    opening_balance_rupees: float = 0.0

@app.get("/")
def read_root():
    return RedirectResponse(url="/dashboard")

@app.post("/api/customers", status_code=201)
def add_customer(data: CustomerIn):
    name    = data.name.strip()
    phone   = data.phone.strip()
    channel = data.channel

    if not name or not phone:
        return JSONResponse({"error": "name and phone are required"}, status_code=400)
    if channel not in ("whatsapp", "sms"):
        return JSONResponse({"error": "channel must be whatsapp or sms"}, status_code=400)

    credit_limit_paise    = round(data.credit_limit_rupees * 100)
    opening_balance_paise = round(data.opening_balance_rupees * 100)

    conn = db.get_db()
    try:
        customer_id = db.get_or_create_customer(phone)
        conn.execute("INSERT OR IGNORE INTO merchants (id, name, email, password_hash) VALUES (1, 'Jitender', 'j@b.com', 'hash')")
        conn.execute("INSERT OR IGNORE INTO shops (id, merchant_id, name) VALUES (1, 1, 'Jitender and Brothers')")
        
        conn.execute(
            "INSERT INTO shop_customer (shop_id, customer_id, name, channel, credit_limit_paise, opening_balance_paise) VALUES (?,?,?,?,?,?)",
            (1, customer_id, name, channel, credit_limit_paise, opening_balance_paise)
        )
        conn.commit()
        shop_customer_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        
        try:
            db.log_activity(merchant_id=1, action_type="Customer Added", channel="Dashboard", notes=f"Added customer {name}")
        except Exception:
            pass
            
        return {"id": shop_customer_id, "name": name, "phone": phone}
    except Exception as e:
        conn.rollback()
        if "UNIQUE constraint failed" in str(e):
            return JSONResponse({"error": "Customer already registered in shop"}, status_code=409)
        return JSONResponse({"error": str(e)}, status_code=500)
    finally:
        conn.close()

@app.get("/api/customers")
def list_customers():
    conn = db.get_db()
    rows = conn.execute(
        "SELECT sc.id, sc.name, c.phone, sc.channel, sc.credit_limit_paise FROM shop_customer sc JOIN customers c ON sc.customer_id = c.id WHERE sc.shop_id = 1 ORDER BY sc.name"
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        balance_paise = db.get_balance(r["id"])
        result.append({
            "id": r["id"],
            "name": r["name"],
            "phone": r["phone"],
            "channel": r["channel"],
            "balance_rupees": balance_paise / 100,
            "credit_limit_rupees": r["credit_limit_paise"] / 100,
            "over_limit": balance_paise > r["credit_limit_paise"],
        })
    return result

# ─── Twilio webhook ──────────────────────────────────────────────────────────

@app.post("/webhook")
async def webhook(
    Body: str = Form(default=""),
    From: str = Form(default="")
):
    from twilio.twiml.messaging_response import MessagingResponse
    incoming = Body.strip()
    resp = MessagingResponse()
    conn = db.get_db()

    if incoming.lower() == "summary":
        customers = conn.execute("SELECT sc.id, sc.name FROM shop_customer sc WHERE sc.shop_id = 1 ORDER BY sc.name").fetchall()
        conn.close()
        if customers:
            lines = ["Outstanding balances:"]
            for c in customers:
                bal = db.get_balance(c["id"]) / 100
                lines.append(f"  {c['name']}: Rs.{bal:.0f}")
            resp.message("\n".join(lines))
        else:
            resp.message("No customers yet.")
        return HTMLResponse(str(resp), media_type="text/xml")
    elif incoming.lower() == "menu":
        resp.message(
            "KhataBot Menu:\n"
            "Log credit: Name Amount (e.g. Ramesh 500)\n"
            "SUMMARY: see all balances"
        )
        conn.close()
        return HTMLResponse(str(resp), media_type="text/xml")

    intel_failed = False
    intel_res = None
    try:
        try:
            from .intelligence import engine
        except ImportError:
            from intelligence import engine
        active_customers_rows = conn.execute("SELECT sc.id, sc.name, c.phone, sc.channel, sc.credit_limit_paise FROM shop_customer sc JOIN customers c ON sc.customer_id = c.id WHERE sc.shop_id = 1").fetchall()
        active_customers = [dict(r) for r in active_customers_rows]
        intel_res = engine.process_transaction(incoming, active_customers)
    except Exception as e:
        print(f"Intelligence engine error: {e}")
        intel_failed = True

    name, amount = None, None
    customer = None
    items = []

    if intel_failed:
        parts = incoming.split()
        if len(parts) == 2:
            try:
                name = parts[0].capitalize()
                amount = float(parts[1])
                customer = conn.execute("SELECT sc.id, sc.name, c.phone, sc.channel, sc.credit_limit_paise FROM shop_customer sc JOIN customers c ON sc.customer_id = c.id WHERE sc.name = ? AND sc.shop_id = 1", (name,)).fetchone()
            except ValueError:
                pass
    else:
        if "error" in intel_res:
            pass
        elif intel_res["status"] == "exact_match" and not intel_res.get("confirmation_required", False):
            customer = intel_res["customer"]
            name = customer["name"]
            amount = intel_res["amount"]
            items = intel_res.get("items", [])
        elif intel_res["status"] == "exact_match" and intel_res.get("confirmation_required", True):
            resp.message(f"Did you mean to log Rs.{intel_res['amount']:.0f} for {intel_res['customer']['name']}? (Confidence: {intel_res['confidence']:.1f}%). Please re-enter exact name.")
            conn.close()
            return HTMLResponse(str(resp), media_type="text/xml")
        elif intel_res["status"] == "ambiguous":
            candidates = [c['name'] for c in intel_res["candidates"]]
            resp.message(f"Ambiguous customer name. Did you mean: {', '.join(candidates)}?")
            conn.close()
            return HTMLResponse(str(resp), media_type="text/xml")
        elif intel_res["status"] == "new_customer":
            resp.message(f"Customer '{intel_res['customer']['name']}' not found. Add them via the dashboard first.")
            conn.close()
            return HTMLResponse(str(resp), media_type="text/xml")

    if customer and amount is not None:
        amount_paise = round(amount * 100)
        conn.execute(
            "INSERT INTO transactions (shop_customer_id, amount_paise, type) VALUES (?,?,?)",
            (customer["id"], amount_paise, "credit")
        )
        conn.commit()

        try:
            notes = "Logged credit via WhatsApp"
            if items:
                notes += f" for items: {', '.join(items)}"
            db.log_activity(merchant_id=1, action_type="Credit Logged", customer_id=customer["id"], amount_paise=amount_paise, channel="WhatsApp", notes=notes)
        except Exception as e:
            print(f"Failed to log activity: {e}")

        balance_paise = db.get_balance(customer["id"])
        balance_rs = balance_paise / 100
        limit_rs   = customer["credit_limit_paise"] / 100

        reply = f"Logged: {name} owes Rs.{amount:.0f} more. Total: Rs.{balance_rs:.0f}"

        if customer.get("phone"):
            if balance_paise > customer["credit_limit_paise"]:
                reply += f"\n⚠️ {name} has crossed the limit of Rs.{limit_rs:.0f}!"
                try:
                    messaging.send_message(
                        customer["phone"], customer["channel"],
                        messaging.msg_limit_exceeded(name, amount, balance_rs, limit_rs)
                    )
                except:
                    pass
            else:
                try:
                    messaging.send_message(
                        customer["phone"], customer["channel"],
                        messaging.msg_credit(name, amount, balance_rs)
                    )
                except:
                    pass
        conn.close()
        resp.message(reply)
        return HTMLResponse(str(resp), media_type="text/xml")
        
    if not intel_failed and intel_res and intel_res.get("status") in ["ambiguous", "new_customer", "exact_match"]:
        pass
    else:
        conn.execute("INSERT INTO queries (message) VALUES (?)", (incoming,))
        conn.commit()
        resp.message("Command not recognised. Type MENU for options.")
        
    conn.close()
    return HTMLResponse(str(resp), media_type="text/xml")

# ─── Dashboard ───────────────────────────────────────────────────────────────

DASHBOARD_HTML = """
<!DOCTYPE html>
<html>
<head><title>KhataBot Dashboard</title>
<style>
  body { font-family: Arial, sans-serif; max-width: 900px; margin: 40px auto; padding: 0 20px; }
  table { width: 100%; border-collapse: collapse; margin: 20px 0; }
  th, td { padding: 10px; border: 1px solid #ddd; text-align: left; }
  th { background: #f5f5f5; }
  .over { color: #c0392b; font-weight: bold; }
  .query-box { background: #fff9e6; padding: 15px; margin: 10px 0; border-left: 4px solid #f0a500; }
  input, textarea, select { width: 100%; padding: 8px; margin: 5px 0; box-sizing: border-box; }
  button { background: #25d366; color: white; border: none; padding: 10px 20px; cursor: pointer; border-radius: 4px; }
  .section { margin: 30px 0; }
  #add-msg { margin-top: 8px; font-size: 14px; }
</style>
</head>
<body>
<h2>KhataBot — Jitender and Brothers</h2>
<a href="/activity" style="display:inline-block; margin-bottom: 20px; background: #3498db; color: white; padding: 10px; text-decoration: none; border-radius: 4px;">View Activity Timeline →</a>

<div class="section">
  <h3>Add Customer</h3>
  <input id="cname" placeholder="Full name" />
  <input id="cphone" placeholder="Phone (10 digits, no +91)" maxlength="10" />
  <select id="cchannel">
    <option value="whatsapp">WhatsApp</option>
    <option value="sms">SMS</option>
  </select>
  <input id="climit" placeholder="Credit limit (Rs)" type="number" value="2000" />
  <input id="copening" placeholder="Opening balance (Rs) — existing dues before KhataBot" type="number" value="0" />
  <button onclick="addCustomer()">Add Customer</button>
  <p id="add-msg"></p>
</div>

<div class="section">
  <h3>Customer Balances</h3>
  <table>
    <tr><th>Name</th><th>Phone</th><th>Channel</th><th>Balance</th><th>Limit</th><th>Status</th></tr>
    {% for c in customers %}
    <tr>
      <td>{{ c.name }}</td>
      <td>{{ c.phone }}</td>
      <td>{{ c.channel }}</td>
      <td>Rs.{{ "%.0f"|format(c.balance_rs) }}</td>
      <td>Rs.{{ "%.0f"|format(c.limit_rs) }}</td>
      <td class="{{ 'over' if c.over_limit else '' }}">{{ '⚠️ Over limit' if c.over_limit else 'OK' }}</td>
    </tr>
    {% endfor %}
  </table>
</div>

<div class="section">
  <h3>Open Queries</h3>
  {% for q in queries %}
  <div class="query-box">
    <strong>Query #{{ q.id }}</strong> — {{ q.created_at }}<br>
    {{ q.message }}<br><br>
    <form method="POST" action="/reply">
      <input type="hidden" name="query_id" value="{{ q.id }}">
      <textarea name="reply_text" rows="2" placeholder="Type your reply..."></textarea>
      <button type="submit">Send Reply</button>
    </form>
  </div>
  {% endfor %}
  {% if not queries %}<p>No open queries.</p>{% endif %}
</div>

<div class="section">
  <h3>Broadcast Message</h3>
  <form method="POST" action="/broadcast">
    <textarea name="message" rows="3" placeholder="Type offer or announcement..."></textarea><br>
    <button type="submit">Send to All Customers</button>
  </form>
</div>

<script>
async function addCustomer() {
  const msg = document.getElementById('add-msg');
  msg.style.color = 'black';
  msg.textContent = 'Saving...';
  const res = await fetch('/api/customers', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      name: document.getElementById('cname').value,
      phone: '+91' + document.getElementById('cphone').value,
      channel: document.getElementById('cchannel').value,
      credit_limit_rupees: parseFloat(document.getElementById('climit').value) || 2000,
      opening_balance_rupees: parseFloat(document.getElementById('copening').value) || 0
    })
  });
  const data = await res.json();
  if (res.ok) {
    msg.style.color = 'green';
    msg.textContent = data.name + ' added successfully.';
    setTimeout(() => location.reload(), 1000);
  } else {
    msg.style.color = 'red';
    msg.textContent = data.error;
  }
}
</script>
</body>
</html>
"""

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    from jinja2 import Template
    conn = db.get_db()
    rows    = conn.execute("SELECT sc.id, sc.name, c.phone, sc.channel, sc.credit_limit_paise FROM shop_customer sc JOIN customers c ON sc.customer_id = c.id WHERE sc.shop_id = 1 ORDER BY sc.name").fetchall()
    queries = conn.execute("SELECT * FROM queries WHERE status = 'open' ORDER BY created_at DESC").fetchall()
    conn.close()

    customers = []
    for r in rows:
        bal_paise = db.get_balance(r["id"])
        customers.append({
            "name": r["name"],
            "phone": r["phone"],
            "channel": r["channel"],
            "balance_rs": bal_paise / 100,
            "limit_rs": r["credit_limit_paise"] / 100,
            "over_limit": bal_paise > r["credit_limit_paise"],
        })

    queries_list = [dict(q) for q in queries]
    return Template(DASHBOARD_HTML).render(customers=customers, queries=queries_list)

@app.post("/reply")
async def reply(query_id: str = Form(...), reply_text: str = Form(...)):
    conn = db.get_db()
    conn.execute("UPDATE queries SET status = 'resolved' WHERE id = ?", (query_id,))
    conn.commit()
    conn.close()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/dashboard", status_code=303)

@app.post("/broadcast")
async def broadcast(message: str = Form(...)):
    conn = db.get_db()
    customers = conn.execute("SELECT c.phone, sc.channel FROM shop_customer sc JOIN customers c ON sc.customer_id = c.id WHERE sc.shop_id = 1").fetchall()
    conn.close()
    for c in customers:
        messaging.send_message(c["phone"], c["channel"], message)
    try:
        db.log_activity(merchant_id=1, action_type="Broadcast Sent", channel="Dashboard", notes=f"Broadcasted message: {message}")
    except Exception:
        pass
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/dashboard", status_code=303)


# ─── Activity Log ────────────────────────────────────────────────────────────

ACTIVITY_HTML = """
<!DOCTYPE html>
<html>
<head><title>Activity Timeline</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
  body { font-family: Arial, sans-serif; max-width: 900px; margin: 40px auto; padding: 0 20px; }
  .nav { margin-bottom: 20px; }
  .stats { display: flex; gap: 20px; margin-bottom: 20px; flex-wrap: wrap; }
  .stat-box { background: #f5f5f5; padding: 15px; flex: 1; min-width: 150px; border-radius: 4px; text-align: center; }
  .filters { background: #eef; padding: 15px; margin-bottom: 20px; border-radius: 4px; display: flex; gap: 10px; flex-wrap: wrap; }
  input, select, button { padding: 8px; flex: 1; min-width: 150px; box-sizing: border-box; }
  button { background: #25d366; color: white; border: none; cursor: pointer; border-radius: 4px; }
  .timeline { border-left: 3px solid #ddd; margin-left: 20px; padding-left: 20px; }
  .entry { margin-bottom: 20px; position: relative; }
  .entry::before { content: ''; position: absolute; left: -27px; top: 5px; width: 10px; height: 10px; background: #25d366; border-radius: 50%; }
  .time { font-size: 0.8em; color: #888; }
  .action { font-weight: bold; }
  .notes { margin-top: 5px; color: #444; }
  .section { margin: 30px 0; }
</style>
</head>
<body>
<div class="nav">
  <a href="/dashboard" style="text-decoration: none; color: #3498db;">← Back to Dashboard</a>
</div>
<h2>Merchant Activity Timeline</h2>

<div class="stats">
  <div class="stat-box"><h4>Today</h4><p id="stat-today">0</p></div>
  <div class="stat-box"><h4>This Week</h4><p id="stat-week">0</p></div>
  <div class="stat-box"><h4>Credits Logged</h4><p id="stat-credits">Rs. 0</p></div>
  <div class="stat-box"><h4>Payments</h4><p id="stat-payments">Rs. 0</p></div>
</div>

<div class="filters">
  <input type="date" id="filter-date" onchange="loadActivities()">
  <select id="filter-action" onchange="loadActivities()">
    <option value="">All Actions</option>
    <option value="Customer Added">Customer Added</option>
    <option value="Credit Logged">Credit Logged</option>
    <option value="Payment Received">Payment Received</option>
    <option value="Broadcast Sent">Broadcast Sent</option>
    <option value="Manual Entry">Manual Entry</option>
  </select>
  <input type="text" id="filter-customer" placeholder="Search Customer..." onkeyup="loadActivities()">
</div>

<div class="section" style="display:flex; gap:10px;">
  <input type="text" id="manual-notes" placeholder="Activity description...">
  <button onclick="addManualActivity()">Add Activity</button>
</div>

<div class="timeline" id="timeline">
  <!-- Filled by JS -->
</div>

<script>
async function loadActivities() {
  const date = document.getElementById('filter-date').value;
  const action = document.getElementById('filter-action').value;
  const customer = document.getElementById('filter-customer').value;
  
  const params = new URLSearchParams();
  if (date) params.append('date', date);
  if (action) params.append('action_type', action);
  if (customer) params.append('customer_search', customer);
  
  const res = await fetch('/api/activities?' + params.toString());
  const data = await res.json();
  
  const timeline = document.getElementById('timeline');
  timeline.innerHTML = '';
  
  data.logs.forEach(log => {
    const div = document.createElement('div');
    div.className = 'entry';
    let content = `<div class="time">${log.timestamp} | ${log.channel || 'System'}</div>`;
    content += `<div class="action">${log.action_type}</div>`;
    if (log.customer_name) {
      content += `<div>Customer: <strong>${log.customer_name}</strong></div>`;
    }
    if (log.amount_paise) {
      content += `<div>Amount: Rs. ${log.amount_paise / 100}</div>`;
    }
    if (log.notes) {
      content += `<div class="notes">${log.notes}</div>`;
    }
    div.innerHTML = content;
    timeline.appendChild(div);
  });
  
  document.getElementById('stat-today').innerText = data.stats.today;
  document.getElementById('stat-week').innerText = data.stats.week;
  document.getElementById('stat-credits').innerText = 'Rs. ' + (data.stats.credits / 100).toFixed(0);
  document.getElementById('stat-payments').innerText = 'Rs. ' + (data.stats.payments / 100).toFixed(0);
}

async function addManualActivity() {
  const notes = document.getElementById('manual-notes').value;
  if (!notes) return;
  
  await fetch('/api/activities', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ notes: notes })
  });
  
  document.getElementById('manual-notes').value = '';
  loadActivities();
}

// Initial load
loadActivities();
</script>
</body>
</html>
"""

@app.get("/api/activities")
def api_get_activities(date: str = None, action_type: str = None, customer_search: str = None):
    logs = db.get_activity_logs(1, limit=500)
    
    filtered_logs = []
    stats = {"today": 0, "week": 0, "credits": 0, "payments": 0}
    
    now = datetime.now()
    
    for l in logs:
        l_dict = dict(l)
        
        try:
            # Handle timestamps with fractional seconds that sqlite might generate occasionally
            ts = l_dict['timestamp'].split('.')[0]
            l_date = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            
            if l_date.date() == now.date():
                stats['today'] += 1
            if (now - l_date).days <= 7:
                stats['week'] += 1
        except Exception:
            pass # fallback if timestamp format varies
            
        if l_dict['action_type'] == 'Credit Logged' and l_dict['amount_paise']:
            stats['credits'] += l_dict['amount_paise']
        if l_dict['action_type'] == 'Payment Received' and l_dict['amount_paise']:
            stats['payments'] += l_dict['amount_paise']
            
        if date and not l_dict['timestamp'].startswith(date):
            continue
        if action_type and l_dict['action_type'] != action_type:
            continue
        if customer_search and customer_search.lower() not in (l_dict.get('customer_name') or "").lower():
            continue
            
        filtered_logs.append(l_dict)
        
    return {"logs": filtered_logs, "stats": stats}

@app.post("/api/activities")
def api_post_activity(data: ActivityIn):
    try:
        db.log_activity(
            merchant_id=1, 
            action_type="Manual Entry", 
            channel="Offline", 
            notes=data.notes, 
            created_by="Dashboard User"
        )
    except Exception:
        pass
    return {"success": True}
    
@app.get("/activity", response_class=HTMLResponse)
def activity_page():
    return ACTIVITY_HTML

# ─── Scheduler ───────────────────────────────────────────────────────────────

def send_month_end_reminders():
    if datetime.now().day == 28:
        conn = db.get_db()
        customers = conn.execute(
            "SELECT id, name, phone, channel FROM customers WHERE phone IS NOT NULL"
        ).fetchall()
        conn.close()
        for c in customers:
            bal_rs = db.get_balance(c["id"]) / 100
            if bal_rs > 0:
                messaging.send_message(
                    c["phone"], c["channel"],
                    messaging.msg_month_end(c["name"], bal_rs)
                )

scheduler = BackgroundScheduler()
scheduler.add_job(send_month_end_reminders, "cron", hour=9, minute=0)
scheduler.start()
