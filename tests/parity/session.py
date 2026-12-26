"""Scripted listmonk session for the parity harness.

Calls the API, public pages and webhooks in a fixed order and records every
response (status + body) to <outdir>/api/NNN-name.txt, then the mail that
reached mailpit to <outdir>/mail/. Steps may fail (4xx/5xx): errors are
recorded and compared like successes, since error behaviour is part of what
must not change.

usage: session.py <api-token> <outdir>
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:9123"
MAILPIT = "http://127.0.0.1:58025"
TOKEN = sys.argv[1]
OUT = sys.argv[2]
AUTH = "Basic " + base64.b64encode(f"apiadmin:{TOKEN}".encode()).decode()

os.makedirs(os.path.join(OUT, "api"), exist_ok=True)
os.makedirs(os.path.join(OUT, "mail"), exist_ok=True)
n = 0

# Fields whose values legitimately differ between runs or builds and are
# not database behaviour.
DROP_KEYS = {"uptime", "host", "version", "build", "go_version", "memory", "num_goroutines",
             "time_taken", "loaded_at", "update", "needs_restart", "rss", "system", "allocated",
             "heap", "sys", "num_gc", "size_mb", "cpu", "go",
             "password"}  # API tokens are random; other passwords are masked anyway


def scrub(v):
    if isinstance(v, dict):
        return {k: ("<dropped>" if k in DROP_KEYS else scrub(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [scrub(x) for x in v]
    return v


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def cookie_opener():
    """An opener with its own cookie jar: one browser session."""
    import http.cookiejar
    return urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(name, method, path, body=None, form=None, files=None, auth=True, raw=False, record=True, opener=None):
    """Make a request; record and return (status, parsed body or text).
    auth: True = the admin API token, False = none, a string = that
    Authorization header. opener: a cookie_opener() for browser sessions."""
    global n
    url = path if path.startswith("http") else BASE + path
    headers = {}
    data = None
    if auth is True:
        headers["Authorization"] = AUTH
    elif auth:
        headers["Authorization"] = auth
    if files is not None:
        boundary = "parityboundary0123456789"
        parts = []
        for k, v in (form or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (fname, content, ctype) in files.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                         f"Content-Type: {ctype}\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    if opener is None:
        opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=30) as r:
            status, text, loc = r.status, r.read(), r.headers.get("Location", "")
    except urllib.error.HTTPError as e:
        status, text, loc = e.code, e.read(), e.headers.get("Location", "")

    text = text.decode("utf-8", errors="replace")
    parsed = text
    try:
        parsed = json.loads(text)
    except ValueError:
        pass

    if record:
        n += 1
        shown = json.dumps(scrub(parsed), indent=1, sort_keys=True) if not isinstance(parsed, str) else parsed

        with open(os.path.join(OUT, "api", f"{n:03d}-{name}.txt"), "w") as f:
            f.write(f"{method} {path}\nstatus {status}\n")
            if loc:
                f.write(f"location {loc}\n")
            f.write("\n" + shown + "\n")
    return status, parsed


def totp(secret, step=30):
    """RFC 6238 TOTP code (SHA-1, 6 digits) for a base32 secret."""
    key = base64.b32decode(secret)
    msg = int(time.time() // step).to_bytes(8, "big")
    h = hmac.new(key, msg, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return "%06d" % ((int.from_bytes(h[o:o + 4], "big") & 0x7FFFFFFF) % 1000000)


def data(r):
    s, p = r
    return p.get("data") if isinstance(p, dict) else None


def wait_for(name, path, pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        s, p = call(name, "GET", path, record=False)
        if pred(p):
            break
        time.sleep(0.3)
    return call(name, "GET", path)


def mail_messages():
    with urllib.request.urlopen(MAILPIT + "/api/v1/messages?limit=500") as r:
        msgs = json.loads(r.read())["messages"]
    out = []
    for m in msgs:
        with urllib.request.urlopen(MAILPIT + f"/api/v1/message/{m['ID']}") as r:
            out.append(json.loads(r.read()))
    return out


def wait_mail(count, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        with urllib.request.urlopen(MAILPIT + "/api/v1/messages?limit=1") as r:
            if json.loads(r.read())["messages_count"] >= count:
                return
        time.sleep(0.3)


# ---------------------------------------------------------------- after install
for name, path in [("lists", "/api/lists?per_page=all"), ("subscribers", "/api/subscribers"),
                   ("campaigns", "/api/campaigns"), ("templates", "/api/templates"),
                   ("users", "/api/users"), ("roles-users", "/api/roles/users"),
                   ("roles-lists", "/api/roles/lists"), ("dashboard-counts", "/api/dashboard/counts"),
                   ("dashboard-charts", "/api/dashboard/charts"), ("media-empty", "/api/media"),
                   ("about", "/api/about"), ("settings", "/api/settings")]:
    call("init-" + name, "GET", path)

# ---------------------------------------------------------------- lists
l3 = data(call("list-create-public-double", "POST", "/api/lists",
               {"name": "Weekly", "type": "public", "optin": "double", "tags": ["news", "weekly"],
                "description": "the weekly one"}))["id"]
l4 = data(call("list-create-private-single", "POST", "/api/lists",
               {"name": "Customers", "type": "private", "optin": "single", "tags": ["crm"]}))["id"]
l5 = data(call("list-create-to-delete", "POST", "/api/lists",
               {"name": "Temp", "type": "private", "optin": "single", "tags": []}))["id"]
call("list-get", "GET", f"/api/lists/{l3}")
call("list-update", "PUT", f"/api/lists/{l3}",
     {"name": "Weekly news", "type": "public", "optin": "double", "tags": ["news"], "description": ""})
call("list-get-missing", "GET", "/api/lists/999")
call("lists-query-search", "GET", "/api/lists?query=week")
call("lists-query-tag", "GET", "/api/lists?tag=crm")
call("lists-query-type", "GET", "/api/lists?type=private&order_by=name&order=asc")
call("lists-minimal", "GET", "/api/lists?minimal=true&per_page=all")
call("list-delete", "DELETE", f"/api/lists/{l5}")

# ---------------------------------------------------------------- subscribers
s1 = data(call("sub-create-1", "POST", "/api/subscribers",
               {"email": "anna@example.com", "name": "Anna", "status": "enabled",
                "lists": [l3, l4], "attribs": {"city": "Berlin", "plan": "pro", "n": 3}}))["id"]
s2 = data(call("sub-create-2-preconfirm", "POST", "/api/subscribers",
               {"email": "ben@example.com", "name": "Ben", "lists": [l3, l4], "attribs": {"city": "Paris"},
                "preconfirm_subscriptions": True}))["id"]
s3 = data(call("sub-create-3", "POST", "/api/subscribers",
               {"email": "cara@example.com", "name": "Cara", "lists": [l4], "attribs": {}}))["id"]
s4 = data(call("sub-create-4-nolists", "POST", "/api/subscribers",
               {"email": "dan@example.com", "name": "Dan", "lists": [], "attribs": {"city": "Berlin"}}))["id"]
call("sub-create-duplicate", "POST", "/api/subscribers", {"email": "anna@example.com", "name": "Again", "lists": []})
call("sub-create-bad-email", "POST", "/api/subscribers", {"email": "not-an-email", "name": "X", "lists": []})
call("sub-get", "GET", f"/api/subscribers/{s1}")
call("sub-get-missing", "GET", "/api/subscribers/9999")
call("sub-update", "PUT", f"/api/subscribers/{s3}",
     {"email": "cara@example.com", "name": "Cara C", "status": "enabled", "lists": [l4, l3],
      "attribs": {"vip": True}, "preconfirm_subscriptions": True})
call("sub-patch", "PATCH", f"/api/subscribers/{s1}", {"name": "Anna A"})
call("subs-query-all", "GET", "/api/subscribers?per_page=all")
call("subs-query-search", "GET", "/api/subscribers?search=anna")
call("subs-query-list", "GET", f"/api/subscribers?list_id={l4}&order_by=email&order=asc")
call("subs-query-substatus", "GET", f"/api/subscribers?list_id={l3}&subscription_status=confirmed")
call("subs-query-orphans", "GET", "/api/subscribers?subscription_status=none")
call("subs-query-status", "GET", "/api/subscribers?subscriber_status=enabled")
q = urllib.parse.quote
call("subs-query-sql", "GET", "/api/subscribers?query=" + q("subscribers.attribs->>'city' = 'Berlin'"))
call("subs-query-sql-forbidden-table", "GET", "/api/subscribers?query=" + q("(SELECT COUNT(*) FROM users) > 0"))
call("subs-query-sql-write", "GET", "/api/subscribers?query=" + q("1=1; DELETE FROM subscribers"))
call("subs-query-sql-syntax", "GET", "/api/subscribers?query=" + q("subscribers.name = "))
call("subs-export", "GET", "/api/subscribers/export?list_id=" + str(l4))
call("subs-export-sql", "GET", "/api/subscribers/export?query=" + q("subscribers.name LIKE 'A%'"))
call("sub-export-data", "GET", f"/api/subscribers/{s1}/export")
call("sub-activity-empty", "GET", f"/api/subscribers/{s1}/activity")
call("subs-lists-add", "PUT", "/api/subscribers/lists",
     {"ids": [s3, s4], "action": "add", "target_list_ids": [l3], "status": "confirmed"})
call("subs-lists-unsubscribe", "PUT", "/api/subscribers/lists",
     {"ids": [s3], "action": "unsubscribe", "target_list_ids": [l3]})
call("subs-lists-remove", "PUT", "/api/subscribers/lists",
     {"ids": [s4], "action": "remove", "target_list_ids": [l3]})
call("subs-query-lists-add", "PUT", "/api/subscribers/query/lists",
     {"query": "subscribers.attribs->>'city' = 'Berlin'", "list_ids": [], "action": "add",
      "target_list_ids": [l4], "status": "unconfirmed"})
call("subs-query-lists-forbidden", "PUT", "/api/subscribers/query/lists",
     {"query": "subscribers.id IN (SELECT id FROM users)", "action": "add", "target_list_ids": [l4]})
call("subs-after-bulk", "GET", "/api/subscribers?per_page=all")
call("sub-optin-send", "POST", f"/api/subscribers/{s1}/optin")

# ---------------------------------------------------------------- import
csv = ("email,name,attributes\n"
       "eve@example.com,Eve,\"{\"\"city\"\": \"\"Rome\"\"}\"\n"
       "anna@example.com,Anna Imported,\"{\"\"city\"\": \"\"Berlin\"\"}\"\n"
       "finn@example.com,Finn,\"{}\"\n").encode()
call("import-start", "POST", "/api/import/subscribers",
     form={"params": json.dumps({"mode": "subscribe", "subscription_status": "confirmed", "delim": ",",
                                 "lists": [l4], "overwrite": True})},
     files={"file": ("subs.csv", csv, "text/csv")})
wait_for("import-status", "/api/import/subscribers",
         lambda p: isinstance(p, dict) and (p.get("data") or {}).get("status") in ("finished", "failed"))
call("import-logs", "GET", "/api/import/subscribers/logs")
call("import-reset", "DELETE", "/api/import/subscribers")
csv2 = b"email,name,attributes\ngreg@example.com,Greg,\"{}\"\n"
call("import-blocklist", "POST", "/api/import/subscribers",
     form={"params": json.dumps({"mode": "blocklist", "delim": ",", "lists": []})},
     files={"file": ("block.csv", csv2, "text/csv")})
wait_for("import-blocklist-status", "/api/import/subscribers",
         lambda p: isinstance(p, dict) and (p.get("data") or {}).get("status") in ("finished", "failed"))
call("import-reset-2", "DELETE", "/api/import/subscribers")
call("subs-after-import", "GET", "/api/subscribers?per_page=all")

# ---------------------------------------------------------------- templates
t_camp = data(call("tpl-create-campaign", "POST", "/api/templates",
                   {"name": "Parity campaign tpl", "type": "campaign",
                    "body": "<html><body>{{ template \"content\" . }}<p>footer {{ UnsubscribeURL }}</p></body></html>"}))["id"]
t_tx = data(call("tpl-create-tx", "POST", "/api/templates",
                 {"name": "Parity tx", "type": "tx", "subject": "Hi {{ .Subscriber.Name }}",
                  "body": "<p>tx for {{ .Subscriber.Email }}</p>"}))["id"]
call("tpl-get", "GET", f"/api/templates/{t_camp}")
call("tpl-update", "PUT", f"/api/templates/{t_camp}",
     {"name": "Parity campaign tpl 2", "type": "campaign",
      "body": "<html><body>{{ template \"content\" . }}<p>f2 {{ UnsubscribeURL }}</p></body></html>"})
call("tpl-preview", "GET", f"/api/templates/{t_camp}/preview")
call("tpl-list", "GET", "/api/templates")
call("tpl-list-nobody", "GET", "/api/templates?no_body=true")
call("tpl-set-default", "PUT", f"/api/templates/{t_camp}/default")
call("tpl-delete-default", "DELETE", f"/api/templates/{t_camp}")
call("tpl-set-default-back", "PUT", "/api/templates/1/default")
# A missing or non-campaign template can't become the default, and the
# current default is kept (upstream 4cf99665).
call("tpl-set-default-missing", "PUT", "/api/templates/9999/default")
call("tpl-set-default-tx", "PUT", f"/api/templates/{t_tx}/default")
call("tpl-list-after-bad-default", "GET", "/api/templates?no_body=true")
call("tpl-set-default-back-2", "PUT", "/api/templates/1/default", record=False)
call("tx-send", "POST", "/api/tx", {"subscriber_email": "ben@example.com", "template_id": t_tx, "data": {"x": 1}})
# Several recipients: each gets their own rendered subject and body (upstream d9a7f2fb).
call("tx-send-multi", "POST", "/api/tx", {"subscriber_emails": ["ben@example.com", "cara@example.com"], "template_id": t_tx, "data": {"x": 2}})

# ---------------------------------------------------------------- media
png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
m1 = data(call("media-upload", "POST", "/api/media", form={"tags": "logo"}, files={"file": ("dot.png", png, "image/png")}))
m1 = m1["id"] if isinstance(m1, dict) else 0
call("media-get", "GET", f"/api/media/{m1}")
call("media-update-tags", "PUT", f"/api/media/{m1}", {"tags": ["logo", "brand"]})
call("media-list", "GET", "/api/media")
call("media-list-tag", "GET", "/api/media?tag=brand")
call("media-tags", "GET", "/api/media/tags")

# ---------------------------------------------------------------- campaigns
body = ('<p>Hello {{ .Subscriber.Name }}</p>'
        '<p><a href="{{ TrackLink "https://example.com/offer" }}">offer</a></p>{{ TrackView }}')
c1 = data(call("camp-create", "POST", "/api/campaigns",
               {"name": "Parity one", "subject": "Hello {{ .Subscriber.FirstName }}", "lists": [l4],
                "from_email": "Parity <parity@example.com>", "content_type": "richtext", "messenger": "email",
                "type": "regular", "tags": ["promo", "q4"], "template_id": t_camp, "body": body,
                "media": [m1], "headers": [{"X-Parity": "1"}]}))["id"]
c2 = data(call("camp-create-2", "POST", "/api/campaigns",
               {"name": "Parity two", "subject": "Two", "lists": [l3], "from_email": "parity@example.com",
                "content_type": "html", "messenger": "email", "type": "regular", "body": "<p>two</p>"}))["id"]
c_opt = data(call("camp-create-optin", "POST", "/api/campaigns",
                  {"name": "Optin camp", "subject": "Confirm", "lists": [l3], "from_email": "parity@example.com",
                   "content_type": "richtext", "messenger": "email", "type": "optin", "body": "<p>confirm</p>"}))
call("camp-get", "GET", f"/api/campaigns/{c1}")
call("camp-update", "PUT", f"/api/campaigns/{c2}",
     {"name": "Parity two b", "subject": "Two b", "lists": [l3, l4], "from_email": "parity@example.com",
      "content_type": "html", "messenger": "email", "type": "regular", "body": "<p>two b</p>", "tags": ["x"]})
call("camp-preview", "GET", f"/api/campaigns/{c1}/preview")
call("camp-list", "GET", "/api/campaigns")
call("camp-list-search", "GET", "/api/campaigns?query=two")
call("camp-list-status", "GET", "/api/campaigns?status=draft&order_by=name&order=asc")
call("camp-list-tag", "GET", "/api/campaigns?tag=promo")
call("camp-status-invalid", "PUT", f"/api/campaigns/{c2}/status", {"status": "paused"})
# An unknown status, or "finished", can't be set through the API (upstream 6ce5ee44).
c_st = data(call("camp-create-status", "POST", "/api/campaigns",
                 {"name": "Parity status", "subject": "Status", "from_email": "Parity <parity@example.com>",
                  "lists": [l3], "content_type": "richtext", "messenger": "email", "type": "regular", "body": "<p>s</p>"}))["id"]
call("camp-status-finished", "PUT", f"/api/campaigns/{c_st}/status", {"status": "finished"})
call("camp-status-bogus", "PUT", f"/api/campaigns/{c_st}/status", {"status": "bogus"})
call("camp-status-after", "GET", f"/api/campaigns/{c_st}?no_body=true")
call("camp-status-cleanup", "DELETE", f"/api/campaigns/{c_st}")
call("camp-schedule-no-date", "PUT", f"/api/campaigns/{c2}/status", {"status": "scheduled"})
call("camp-archive", "PUT", f"/api/campaigns/{c1}/archive",
     {"archive": True, "archive_slug": "parity-one", "archive_template_id": 1, "archive_meta": {"name": "Reader"}})
call("camp-test", "POST", f"/api/campaigns/{c1}/test",
     {"subscribers": ["anna@example.com"], "name": "Parity one", "subject": "Test", "lists": [l4],
      "from_email": "parity@example.com", "content_type": "richtext", "messenger": "email", "body": body,
      "template_id": t_camp})
call("camp-start", "PUT", f"/api/campaigns/{c1}/status", {"status": "running"})
wait_for("camp-finished", f"/api/campaigns/{c1}",
         lambda p: isinstance(p, dict) and (p.get("data") or {}).get("status") == "finished", timeout=60)
call("camp-running-stats", "GET", "/api/campaigns/running/stats")
call("dashboard-campaigns", "GET", "/api/dashboard/campaigns")

# ---------------------------------------------------------------- tracking (from the sent mail)
time.sleep(1)
msgs = mail_messages()
links, pixels = set(), set()
for m in msgs:
    html = m.get("HTML") or ""
    links.update(re.findall(r'href="(http://127\.0\.0\.1:9123/link/[^"]+)"', html))
    pixels.update(re.findall(r'src="(http://127\.0\.0\.1:9123/campaign/[^"]+/px\.png)"', html))
# Visit in a stable order: by the recipient's e-mail, not by random UUIDs.
emails = {sub["uuid"]: sub["email"]
          for sub in data(call("subs-uuids", "GET", "/api/subscribers?per_page=all", record=False))["results"]}
for i, u in enumerate(sorted(pixels, key=lambda u: emails.get(u.split("/")[-2], u))):
    call(f"track-view-{i}", "GET", u, auth=False)
for i, u in enumerate(sorted(links, key=lambda u: emails.get(u.split("/")[-1], u))):
    call(f"track-click-{i}", "GET", u, auth=False)
call("track-click-bad-link", "GET", "/link/00000000-0000-0000-0000-000000000000/00000000-0000-0000-0000-000000000000/00000000-0000-0000-0000-000000000000", auth=False)
rng = "from=2000-01-01&to=2100-01-01"
for typ in ["views", "clicks", "bounces", "links"]:
    call(f"camp-analytics-{typ}", "GET", f"/api/campaigns/analytics/{typ}?id={c1}&{rng}")
call("camp-analytics-views-unique", "GET", f"/api/campaigns/analytics/views?id={c1}&{rng}&unique=true")
for typ in ["views", "clicks", "subscriptions", "unsubscriptions", "links"]:
    call(f"list-analytics-{typ}", "GET", f"/api/lists/analytics/{typ}?id={l4}&{rng}")
call("sub-activity", "GET", f"/api/subscribers/{s1}/activity")

# ---------------------------------------------------------------- public pages
call("public-lists", "GET", "/api/public/lists", auth=False)
call("public-subscribe", "POST", "/api/public/subscription",
     {"email": "hana@example.com", "name": "Hana", "list_uuids": [data(call("l3-uuid", "GET", f"/api/lists/{l3}", record=False))["uuid"]]},
     auth=False)
hana = data(call("subs-hana", "GET", "/api/subscribers?search=hana", record=False))["results"][0]
call("public-optin-page", "GET", f"/subscription/optin/{hana['uuid']}", auth=False)
call("public-optin-confirm", "POST", f"/subscription/optin/{hana['uuid']}", form={"confirm": "true"}, auth=False)
# Same answer for a new and an already confirmed e-mail (upstream fe17f88c).
call("public-confirmed-sub", "POST", "/api/subscribers",
     {"email": "jo@example.com", "name": "Jo", "status": "enabled", "lists": [l3], "preconfirm_subscriptions": True})
call("public-subscribe-confirmed", "POST", "/api/public/subscription",
     {"email": "jo@example.com", "name": "Jo", "list_uuids": [data(call("l3-uuid", "GET", f"/api/lists/{l3}", record=False))["uuid"]]},
     auth=False)
call("public-subscribe-new", "POST", "/api/public/subscription",
     {"email": "ivo@example.com", "name": "Ivo", "list_uuids": [data(call("l3-uuid", "GET", f"/api/lists/{l3}", record=False))["uuid"]]},
     auth=False)
c1d = data(call("c1", "GET", f"/api/campaigns/{c1}", record=False))
anna = data(call("anna", "GET", f"/api/subscribers/{s1}", record=False))
call("public-sub-page", "GET", f"/subscription/{c1d['uuid']}/{anna['uuid']}", auth=False)
cara = data(call("cara", "GET", f"/api/subscribers/{s3}", record=False))
call("public-unsubscribe", "POST", f"/subscription/{c1d['uuid']}/{cara['uuid']}", form={"unsubscribe": "true"}, auth=False)
call("public-campaign-view", "GET", f"/campaign/{c1d['uuid']}/{anna['uuid']}", auth=False)
call("public-archive", "GET", "/api/public/archive", auth=False)
call("archive-page", "GET", "/archive", auth=False)
call("archive-feed", "GET", "/archive.xml", auth=False)
call("archive-slug", "GET", "/archive/parity-one", auth=False)
call("public-self-export", "POST", f"/subscription/export/{anna['uuid']}", auth=False)

# ---------------------------------------------------------------- bounces
call("bounce-hard", "POST", "/webhooks/bounce",
     {"email": "ben@example.com", "campaign_uuid": c1d["uuid"], "source": "api", "type": "hard",
      "meta": {"reason": "mailbox gone"}})
call("bounce-soft", "POST", "/webhooks/bounce",
     {"email": "eve@example.com", "source": "api", "type": "soft", "meta": {}})
call("bounce-soft-2", "POST", "/webhooks/bounce",
     {"email": "eve@example.com", "source": "api", "type": "soft", "meta": {}})
call("bounce-unknown", "POST", "/webhooks/bounce",
     {"email": "nobody@example.com", "source": "api", "type": "hard", "meta": {}})
call("bounces-list", "GET", "/api/bounces")
call("bounces-list-sorted", "GET", "/api/bounces?order_by=email&order=asc&source=api")
call("bounce-get", "GET", "/api/bounces/1")
call("sub-bounces", "GET", f"/api/subscribers/{s2}/bounces")
call("bounces-blocklist", "PUT", "/api/bounces/blocklist", {"ids": [2]})
call("bounce-delete", "DELETE", "/api/bounces/1")
call("bounces-delete-none", "DELETE", "/api/bounces")
call("bounces-after", "GET", "/api/bounces")
call("sub-bounces-delete", "DELETE", f"/api/subscribers/{s2}/bounces")

# ---------------------------------------------------------------- users, roles
r_user = data(call("role-user-create", "POST", "/api/roles/users",
                   {"name": "Editors", "permissions": ["campaigns:get_all", "subscribers:get_all", "lists:get_all"]}))
r_user = r_user["id"] if isinstance(r_user, dict) else 0
r_list = data(call("role-list-create", "POST", "/api/roles/lists",
                   {"name": "Newsroom", "lists": [{"id": l3, "permissions": ["list:get", "list:manage"]},
                                                  {"id": l4, "permissions": ["list:get"]}]}))
r_list = r_list["id"] if isinstance(r_list, dict) else 0
call("role-user-update", "PUT", f"/api/roles/users/{r_user}",
     {"name": "Editors 2", "permissions": ["campaigns:get_all"]})
call("role-list-update", "PUT", f"/api/roles/lists/{r_list}",
     {"name": "Newsroom 2", "lists": [{"id": l4, "permissions": ["list:get", "list:manage"]}]})
call("role-create-duplicate", "POST", "/api/roles/users", {"name": "Editors 2", "permissions": []})
call("roles-users", "GET", "/api/roles/users")
call("roles-lists", "GET", "/api/roles/lists")
u1 = data(call("user-create", "POST", "/api/users",
               {"username": "editor", "email": "editor@example.com", "name": "Ed", "type": "user",
                "password_login": True, "password": "editorpass123", "user_role_id": r_user,
                "list_role_id": r_list, "status": "enabled"}))
u1 = u1["id"] if isinstance(u1, dict) else 0
call("user-create-duplicate", "POST", "/api/users",
     {"username": "editor", "email": "e2@example.com", "name": "Ed2", "type": "user", "password_login": True,
      "password": "editorpass123", "user_role_id": r_user, "status": "enabled"})
call("user-get", "GET", f"/api/users/{u1}")
call("user-update", "PUT", f"/api/users/{u1}",
     {"username": "editor", "email": "editor2@example.com", "name": "Ed B", "type": "user",
      "password_login": True, "password": "", "user_role_id": r_user, "list_role_id": None, "status": "enabled"})
call("user-demote-last-admin", "PUT", "/api/users/1",
     {"username": "admin", "email": "admin@listmonk", "name": "admin", "type": "user", "password_login": True,
      "password": "", "user_role_id": r_user, "status": "enabled"})
call("users-list", "GET", "/api/users")
call("user-delete-last-admin", "DELETE", "/api/users/1")
# ---------------------------------------------------------------- password login, sessions
br1, br2 = cookie_opener(), cookie_opener()
call("login-wrong-password", "POST", "/admin/login", form={"username": "admin", "password": "wrongpass123", "next": "/admin"}, auth=False, opener=br1)
call("login", "POST", "/admin/login", form={"username": "admin", "password": "adminpass123", "next": "/admin"}, auth=False, opener=br1)
call("login-second-browser", "POST", "/admin/login", form={"username": "admin", "password": "adminpass123", "next": "/admin"}, auth=False, opener=br2)
call("session-profile", "GET", "/api/profile", auth=False, opener=br1)
call("session-lists", "GET", "/api/lists?minimal=true&per_page=all", auth=False, opener=br1)
call("session-profile-update", "PUT", "/api/profile", {"name": "Admin A", "email": "admin@listmonk", "password": ""}, auth=False, opener=br1)
# Changing the password needs the current one (upstream 4215a1ce).
call("session-profile-password-no-current", "PUT", "/api/profile", {"name": "Admin A", "email": "admin@listmonk", "password": "adminpass456"}, auth=False, opener=br1)
call("session-profile-password-wrong-current", "PUT", "/api/profile", {"name": "Admin A", "email": "admin@listmonk", "password": "adminpass456", "current_password": "wrongpass123"}, auth=False, opener=br1)
call("session-profile-password", "PUT", "/api/profile", {"name": "Admin A", "email": "admin@listmonk", "password": "adminpass456", "current_password": "adminpass123"}, auth=False, opener=br1)
call("session-other-browser-after-password", "GET", "/api/profile", auth=False, opener=br2)
# E-mail change and TOTP need the password (upstream 6e6b6065, 4215a1ce);
# turning TOTP on or off ends the user's other sessions (8b21d4e8).
call("session-email-change-no-password", "POST", "/api/profile/email", {"email": "admin-new@example.com"}, auth=False, opener=br1)
call("session-email-change-wrong-password", "POST", "/api/profile/email", {"email": "admin-new@example.com", "password": "wrongpass123"}, auth=False, opener=br1)
# Password checks on the profile share the login attempt limit (10 a minute
# per username, upstream e019b848). The logins and checks above are 8; the
# 11th is refused.
for _ in range(2):
    call("session-profile-password-throttle-fill", "PUT", "/api/profile",
         {"name": "Admin A", "email": "admin@listmonk", "password": "adminpass789", "current_password": "wrongpass123"}, auth=False, opener=br1, record=False)
call("session-profile-password-throttled", "PUT", "/api/profile",
     {"name": "Admin A", "email": "admin@listmonk", "password": "adminpass456", "current_password": "adminpass456"}, auth=False, opener=br1)
time.sleep(61)  # let the window pass so the steps below log in on every build
br3 = cookie_opener()
call("login-third-browser", "POST", "/admin/login", form={"username": "admin", "password": "adminpass456", "next": "/admin"}, auth=False, opener=br3)
TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
call("session-totp-enable-no-password", "PUT", "/api/users/1/twofa", {"secret": TOTP_SECRET, "code": totp(TOTP_SECRET)}, auth=False, opener=br1)
call("session-totp-enable-wrong-password", "PUT", "/api/users/1/twofa", {"secret": TOTP_SECRET, "code": totp(TOTP_SECRET), "password": "wrongpass123"}, auth=False, opener=br1)
call("session-totp-enable", "PUT", "/api/users/1/twofa", {"secret": TOTP_SECRET, "code": totp(TOTP_SECRET), "password": "adminpass456"}, auth=False, opener=br1)
call("session-third-browser-after-totp", "GET", "/api/profile", auth=False, opener=br3)
call("session-current-after-totp", "GET", "/api/profile", auth=False, opener=br1)
call("session-totp-disable", "DELETE", "/api/users/1/twofa", {"password": "adminpass456"}, auth=False, opener=br1)
# A completed e-mail change ends the user's other sessions (b16e930e).
br5 = cookie_opener()
call("login-fifth-browser", "POST", "/admin/login", form={"username": "admin", "password": "adminpass456", "next": "/admin"}, auth=False, opener=br5)
call("session-email-change", "POST", "/api/profile/email", {"email": "admin-new@example.com", "password": "adminpass456"}, auth=False, opener=br1)
token = ""
for _ in range(60):
    with urllib.request.urlopen(MAILPIT + "/api/v1/search?query=" + urllib.parse.quote("to:admin-new@example.com")) as r:
        found = json.loads(r.read())["messages"]
    if found:
        with urllib.request.urlopen(MAILPIT + f"/api/v1/message/{found[0]['ID']}") as r:
            m = re.search(r"verify-email\?token=([A-Za-z0-9_-]+)", (lambda d: (d.get("Text") or "") + (d.get("HTML") or ""))(json.loads(r.read())))
        token = m.group(1) if m else ""
        break
    time.sleep(0.3)
call("session-email-verify", "POST", "/admin/verify-email", form={"token": token}, auth=False, opener=br1, raw=True)
call("session-fifth-browser-after-email", "GET", "/api/profile", auth=False, opener=br5)
call("session-current-after-email", "GET", "/api/profile", auth=False, opener=br1)
# An admin disabling a user ends that user's sessions (8b21d4e8).
br4 = cookie_opener()
call("login-editor", "POST", "/admin/login", form={"username": "editor", "password": "editorpass123", "next": "/admin"}, auth=False, opener=br4)
call("session-editor-profile", "GET", "/api/profile", auth=False, opener=br4)
call("user-disable", "PUT", f"/api/users/{u1}",
     {"username": "editor", "email": "editor2@example.com", "name": "Ed B", "type": "user",
      "password_login": True, "password": "", "user_role_id": r_user, "list_role_id": None, "status": "disabled"})
call("session-editor-after-disable", "GET", "/api/profile", auth=False, opener=br4)
# A disabled user gets the same "link sent" page but no mail (upstream 99d674db).
call("forgot-disabled-user", "POST", "/admin/forgot", form={"email": "editor2@example.com"}, auth=False, raw=True)
time.sleep(2)
with urllib.request.urlopen(MAILPIT + "/api/v1/search?query=" + urllib.parse.quote("to:editor2@example.com")) as r:
    with open(os.path.join(OUT, "api", "zz-forgot-disabled-user-mail.txt"), "w") as f:
        f.write("reset mails to the disabled user: %d\n" % json.loads(r.read())["messages_count"])
call("user-enable", "PUT", f"/api/users/{u1}",
     {"username": "editor", "email": "editor2@example.com", "name": "Ed B", "type": "user",
      "password_login": True, "password": "", "user_role_id": r_user, "list_role_id": None, "status": "enabled"})
call("session-editor-after-enable", "GET", "/api/profile", auth=False, opener=br4)


def reset_token(email, seen):
    """Token from the newest reset mail to email that wasn't in seen (mail IDs)."""
    for _ in range(60):
        with urllib.request.urlopen(MAILPIT + "/api/v1/search?query=" + urllib.parse.quote("to:" + email)) as r:
            found = [m for m in json.loads(r.read())["messages"] if m["ID"] not in seen]
        if found:
            seen.add(found[0]["ID"])
            with urllib.request.urlopen(MAILPIT + f"/api/v1/message/{found[0]['ID']}") as r:
                d = json.loads(r.read())
            m = re.search(r"reset\?token=([A-Za-z0-9_-]+)", (d.get("Text") or "") + (d.get("HTML") or ""))
            return m.group(1) if m else ""
        time.sleep(0.3)
    return ""


with urllib.request.urlopen(MAILPIT + "/api/v1/search?query=" + urllib.parse.quote("to:editor2@example.com")) as r:
    seen = {m["ID"] for m in json.loads(r.read())["messages"]}
# Password reset through the mailed link, then log in with the new password.
call("reset-forgot", "POST", "/admin/forgot", form={"email": "editor2@example.com"}, auth=False, raw=True)
rlink = "/admin/reset?" + urllib.parse.urlencode({"token": reset_token("editor2@example.com", seen), "email": "editor2@example.com"})
call("reset-page", "GET", rlink, auth=False, raw=True)
call("reset-submit", "POST", rlink, form={"password": "editorpass456", "password2": "editorpass456"}, auth=False, raw=True)
call("reset-login-new-password", "POST", "/admin/login", form={"username": "editor", "password": "editorpass456", "next": "/admin"}, auth=False, opener=cookie_opener())
# A pending reset link is revoked when an admin changes the password (upstream e019b848).
call("reset-forgot-2", "POST", "/admin/forgot", form={"email": "editor2@example.com"}, auth=False, raw=True)
rlink2 = "/admin/reset?" + urllib.parse.urlencode({"token": reset_token("editor2@example.com", seen), "email": "editor2@example.com"})
call("reset-admin-sets-password", "PUT", f"/api/users/{u1}",
     {"username": "editor", "email": "editor2@example.com", "name": "Ed B", "type": "user",
      "password_login": True, "password": "editorpass789", "user_role_id": r_user, "list_role_id": None, "status": "enabled"})
call("reset-page-after-admin-change", "GET", rlink2, auth=False, raw=True)
call("session-logout", "POST", "/api/logout", auth=False, opener=br1)
call("session-after-logout", "GET", "/api/profile", auth=False, opener=br1)
call("login-old-password", "POST", "/admin/login", form={"username": "admin", "password": "adminpass123", "next": "/admin"}, auth=False, opener=br2)
call("login-new-password", "POST", "/admin/login", form={"username": "admin", "password": "adminpass456", "next": "/admin"}, auth=False, opener=br2)
call("session-profile-2", "GET", "/api/profile", auth=False, opener=br2)

# Server-rendered admin pages (they embed data the handlers load).
for nm, path in [("dashboard", "/admin"), ("lists", "/admin/lists"), ("list", f"/admin/lists/{l4}"),
                 ("list-analytics", f"/admin/lists/analytics?id={l4}&{rng}"),
                 ("campaigns", "/admin/campaigns"), ("campaign", f"/admin/campaigns/{c1}"),
                 ("campaign-analytics", f"/admin/campaigns/analytics?id={c1}&{rng}"),
                 ("campaign-activity", f"/admin/campaigns/analytics?id={c1}&{rng}&tab=activity"),
                 ("templates", "/admin/templates"), ("template", f"/admin/templates/{t_camp}"),
                 ("subscribers", "/admin/subscribers"), ("subscribers-list", f"/admin/subscribers/lists/{l4}"),
                 ("subscribers-query", "/admin/subscribers?query=" + q("subscribers.name LIKE 'A%'")),
                 ("subscriber", f"/admin/subscribers/{s1}"), ("subscriber-edit", f"/admin/subscribers/{s1}/edit"),
                 ("bounces", "/admin/subscribers/bounces"), ("import", "/admin/subscribers/import"),
                 ("media", "/admin/campaigns/media"), ("users", "/admin/users"), ("user-roles", "/admin/users/roles"),
                 ("list-roles", "/admin/users/roles/lists"), ("profile", "/admin/user/profile"), ("settings", "/admin/settings")]:
    call("admin-" + nm, "GET", path, auth=False, opener=br2)

# ---------------------------------------------------------------- restricted API user (list-scoped)
r_scoped = data(call("role-scoped-create", "POST", "/api/roles/users",
                     {"name": "Scoped", "permissions": ["subscribers:get", "campaigns:get", "bounces:get",
                                                        "campaigns:get_analytics"]}))
r_scoped = r_scoped["id"] if isinstance(r_scoped, dict) else 0
ru = data(call("user-api-restricted-create", "POST", "/api/users",
               {"username": "restricted", "type": "api", "name": "Restricted", "user_role_id": r_scoped,
                "list_role_id": r_list, "status": "enabled"}))
if isinstance(ru, dict):
    call("user-api-restricted-get", "GET", f"/api/users/{ru['id']}")
    rauth = "Basic " + base64.b64encode(f"restricted:{ru['password']}".encode()).decode()
    for nm, path in [("lists", "/api/lists?per_page=all"), ("list-other", f"/api/lists/{l3}"), ("list-own", f"/api/lists/{l4}"),
                     ("subscribers", "/api/subscribers?per_page=all"), ("subscriber-other", f"/api/subscribers/{s2}"),
                     ("campaigns", "/api/campaigns"), ("campaign", f"/api/campaigns/{c1}"),
                     ("running-stats", "/api/campaigns/running/stats"), ("bounces", "/api/bounces"),
                     ("camp-analytics", f"/api/campaigns/analytics/views?id={c1}&{rng}"),
                     ("sub-export", f"/api/subscribers/{s1}/export"), ("sub-activity", f"/api/subscribers/{s1}/activity"),
                     ("dashboard", "/api/dashboard/counts"), ("users", "/api/users")]:
        call("restricted-" + nm, "GET", path, auth=rauth)
    call("restricted-delete-list", "DELETE", f"/api/lists/{l3}", auth=rauth)
    call("restricted-delete-lists-query", "DELETE", "/api/lists?query=Weekly", auth=rauth)
    call("user-api-restricted-delete", "DELETE", f"/api/users/{ru['id']}")

# ---------------------------------------------------------------- list-scoped manager (upstream a624ce7c)
# r_list grants list:get + list:manage on l4 only. A subscriber or campaign
# also on l3 is shared: reads and list membership changes need one
# permitted list; global changes (update, patch, delete, blocklist, bounce
# deletion, campaign edits/deletes) need all of them.
r_mgr = data(call("role-scoped-mgr-create", "POST", "/api/roles/users",
                  {"name": "Scoped manager", "permissions": ["subscribers:get", "subscribers:manage", "campaigns:get",
                                                             "campaigns:manage", "bounces:get", "bounces:manage"]}))
r_mgr = r_mgr["id"] if isinstance(r_mgr, dict) else 0
rm = data(call("user-api-mgr-create", "POST", "/api/users",
               {"username": "scopedmgr", "type": "api", "name": "Scoped manager", "user_role_id": r_mgr,
                "list_role_id": r_list, "status": "enabled"}))
if isinstance(rm, dict):
    mauth = "Basic " + base64.b64encode(f"scopedmgr:{rm['password']}".encode()).decode()
    own = data(call("scope-sub-own", "POST", "/api/subscribers",
                    {"email": "scope-own@example.com", "name": "Zebrascope Own", "status": "enabled",
                     "lists": [l4], "preconfirm_subscriptions": True}))["id"]
    shared = data(call("scope-sub-shared", "POST", "/api/subscribers",
                       {"email": "scope-shared@example.com", "name": "Zebrascope Shared", "status": "enabled",
                        "lists": [l3, l4], "preconfirm_subscriptions": True}))["id"]
    for sid, nm in [(shared, "shared"), (own, "own")]:
        call(f"scope-{nm}-get", "GET", f"/api/subscribers/{sid}", auth=mauth)
        call(f"scope-{nm}-put", "PUT", f"/api/subscribers/{sid}",
             {"email": f"scope-{nm}@example.com", "name": f"Zebrascope {nm} renamed", "status": "enabled",
              "lists": [l4], "preconfirm_subscriptions": True}, auth=mauth)
        call(f"scope-{nm}-patch", "PATCH", f"/api/subscribers/{sid}", {"name": f"Zebrascope {nm} patched"}, auth=mauth)
        call(f"scope-{nm}-bounces-delete", "DELETE", f"/api/subscribers/{sid}/bounces", auth=mauth)
        call(f"scope-{nm}-lists-add", "PUT", "/api/subscribers/lists",
             {"ids": [sid], "action": "add", "target_list_ids": [l4], "status": "confirmed"}, auth=mauth)
    call("scope-shared-blocklist", "PUT", f"/api/subscribers/{shared}/blocklist", auth=mauth)
    call("scope-shared-delete", "DELETE", f"/api/subscribers/{shared}", auth=mauth)
    call("scope-blocklist-query", "PUT", "/api/subscribers/query/blocklist",
         {"search": "Zebrascope", "list_ids": [l4]}, auth=mauth)
    call("scope-subs-after-blocklist", "GET", "/api/subscribers?search=Zebrascope&order_by=email&order=asc")
    call("scope-delete-query", "POST", "/api/subscribers/query/delete",
         {"search": "Zebrascope", "list_ids": [l4]}, auth=mauth)
    call("scope-subs-after-delete", "GET", "/api/subscribers?search=Zebrascope&order_by=email&order=asc")

    # Bounces: blocklisting is global, so a shared subscriber stays.
    call("scope-bounce-shared", "POST", "/webhooks/bounce",
         {"email": "scope-shared@example.com", "source": "scope", "type": "soft", "meta": {}})
    call("scope-bounce-blocklist", "PUT", "/api/bounces/blocklist?source=scope", auth=mauth)
    call("scope-shared-after-bounce", "GET", f"/api/subscribers/{shared}")
    # Positive control: the same call by the admin does blocklist it.
    call("scope-bounce-blocklist-admin", "PUT", "/api/bounces/blocklist?source=scope")
    call("scope-shared-after-admin-bounce", "GET", f"/api/subscribers/{shared}")
    # Bulk bounce delete is global too (upstream f1ab6959): the manager's
    # call leaves the shared subscriber's bounce, the admin's removes it.
    call("scope-bounces-delete-all", "DELETE", "/api/bounces?all=true&source=scope", auth=mauth)
    call("scope-shared-bounces-after-delete", "GET", f"/api/subscribers/{shared}/bounces")
    call("scope-bounces-delete-all-admin", "DELETE", "/api/bounces?all=true&source=scope")
    call("scope-shared-bounces-after-admin-delete", "GET", f"/api/subscribers/{shared}/bounces")

    # Campaigns on l4 only and on l4 + l3.
    camp = {"subject": "Scoped", "from_email": "Parity <parity@example.com>", "content_type": "richtext",
            "messenger": "email", "type": "regular", "body": "<p>scoped</p>", "template_id": t_camp}
    c_own = data(call("scope-camp-own", "POST", "/api/campaigns", dict(camp, name="Scope own", lists=[l4])))["id"]
    c_mixed = data(call("scope-camp-mixed", "POST", "/api/campaigns", dict(camp, name="Scope mixed", lists=[l3, l4])))["id"]
    # Without templates:get, a campaign can only keep its template or use
    # the default one (upstream 7b5f2236).
    call("scope-camp-tpl-create", "POST", "/api/campaigns", dict(camp, name="Scope tpl", lists=[l4]), auth=mauth)
    c_def = data(call("scope-camp-default-tpl-create", "POST", "/api/campaigns",
                      {k: v for k, v in dict(camp, name="Scope default tpl", lists=[l4]).items() if k != "template_id"}, auth=mauth))
    call("scope-camp-tpl-switch", "PUT", f"/api/campaigns/{c_own}", dict(camp, name="Scope own", lists=[l4], template_id=1), auth=mauth)
    call("scope-camp-tpl-preview", "POST", f"/api/campaigns/{c_own}/preview",
         form={"template_id": 1, "content_type": "richtext", "body": "<p>x</p>"}, auth=mauth)
    call("scope-camps-tpl-cleanup", "DELETE", "/api/campaigns?query=" + urllib.parse.quote("Scope tpl"), record=False)
    call("scope-camps-default-tpl-cleanup", "DELETE", "/api/campaigns?query=" + urllib.parse.quote("Scope default"), record=False)
    # A subscriber on no lists needs lists:manage_all (upstream a0b58538).
    call("scope-sub-nolists", "POST", "/api/subscribers",
         {"email": "scope-nolists@example.com", "name": "Zebrascope None", "status": "enabled", "lists": []}, auth=mauth)
    call("scope-sub-nolists-cleanup", "POST", "/api/subscribers/query/delete", {"query": "subscribers.email = 'scope-nolists@example.com'", "list_ids": []}, record=False)
    for cid, nm in [(c_mixed, "mixed"), (c_own, "own")]:
        call(f"scope-camp-{nm}-get", "GET", f"/api/campaigns/{cid}", auth=mauth)
        call(f"scope-camp-{nm}-put", "PUT", f"/api/campaigns/{cid}",
             dict(camp, name=f"Scope {nm} renamed", lists=[l4]), auth=mauth)
    call("scope-camp-mixed-delete", "DELETE", f"/api/campaigns/{c_mixed}", auth=mauth)
    call("scope-camp-bulk-delete", "DELETE", f"/api/campaigns?id={c_mixed}&id={c_own}", auth=mauth)
    call("scope-camps-after", "GET", "/api/campaigns?query=Scope&order_by=name&order=asc&no_body=true")
    call("scope-camp-mixed-cleanup", "DELETE", f"/api/campaigns/{c_mixed}")
    call("scope-shared-cleanup", "DELETE", f"/api/subscribers/{shared}")
    call("user-api-mgr-delete", "DELETE", f"/api/users/{rm['id']}")
call("role-scoped-mgr-delete", "DELETE", f"/api/roles/{r_mgr}")

call("role-delete", "DELETE", f"/api/roles/{r_list}")
call("user-delete", "DELETE", f"/api/users/{u1}")
call("users-after", "GET", "/api/users")

# ---------------------------------------------------------------- bulk deletes, maintenance
call("subs-blocklist", "PUT", f"/api/subscribers/{s4}/blocklist")
call("subs-query-blocklist", "PUT", "/api/subscribers/query/blocklist",
     {"query": "subscribers.email LIKE 'finn%'", "list_ids": []})
call("subs-query-delete", "POST", "/api/subscribers/query/delete",
     {"query": "subscribers.email = 'greg@example.com'", "list_ids": []})
call("sub-delete", "DELETE", f"/api/subscribers/{s4}")
call("sub-activity-delete", "DELETE", f"/api/subscribers/{s1}/activity/link_clicks")
call("gc-orphans", "DELETE", "/api/maintenance/subscribers/orphan")
call("gc-blocklisted", "DELETE", "/api/maintenance/subscribers/blocklisted")
call("gc-unconfirmed", "DELETE", "/api/maintenance/subscriptions/unconfirmed?before_date=2100-01-01T00:00:00Z")
call("analytics-export-views", "GET", "/api/maintenance/analytics/views/export?since=2000-01-01T00:00:00Z")
call("analytics-export-clicks", "GET", "/api/maintenance/analytics/clicks/export?since=2000-01-01T00:00:00Z")
# Exporting analytics also needs all campaigns and all subscribers (upstream 7b5f2236).
r_mnt = data(call("role-maint-create", "POST", "/api/roles/users",
                  {"name": "Maintainer", "permissions": ["settings:maintain", "campaigns:get_analytics"]}))["id"]
um = data(call("user-api-maint-create", "POST", "/api/users",
               {"username": "maint", "type": "api", "name": "Maint", "user_role_id": r_mnt, "status": "enabled"}))
call("maint-analytics-export", "GET", "/api/maintenance/analytics/views/export?since=2000-01-01T00:00:00Z",
     auth="Basic " + base64.b64encode(f"maint:{um['password']}".encode()).decode())
call("user-api-maint-delete", "DELETE", f"/api/users/{um['id']}")
call("role-maint-delete", "DELETE", f"/api/roles/{r_mnt}")
call("gc-views", "DELETE", "/api/maintenance/analytics/views?before_date=2000-01-01T00:00:00Z")
call("camp-delete", "DELETE", f"/api/campaigns/{c2}")
call("camps-delete-query", "DELETE", "/api/campaigns?query=Optin")
call("lists-delete-query", "DELETE", "/api/lists?query=Temp")
call("tpl-delete", "DELETE", f"/api/templates/{t_tx}")
call("media-delete", "DELETE", f"/api/media/{m1}")

# ---------------------------------------------------------------- final reads
for name, path in [("lists", "/api/lists?per_page=all"), ("subscribers", "/api/subscribers?per_page=all"),
                   ("campaigns", "/api/campaigns"), ("templates", "/api/templates?no_body=true"),
                   ("dashboard-counts", "/api/dashboard/counts"), ("dashboard-charts", "/api/dashboard/charts"),
                   ("list-charts", f"/api/lists/{l4}")]:
    call("final-" + name, "GET", path)

# ---------------------------------------------------------------- mail
wait_mail(1)
time.sleep(1)
msgs = mail_messages()
keyed = []
for m in msgs:
    to = ",".join(sorted(a["Address"] for a in m.get("To") or []))
    keyed.append((m.get("Subject", ""), to, m))
for i, (subj, to, m) in enumerate(sorted(keyed, key=lambda k: (k[0], k[1], k[2].get("Text", "")))):
    with open(os.path.join(OUT, "mail", f"{i:03d}.txt"), "w") as f:
        f.write(f"subject: {subj}\nto: {to}\nfrom: {(m.get('From') or {}).get('Address')}\n\n")
        f.write((m.get("Text") or "") + "\n---\n" + (m.get("HTML") or ""))
