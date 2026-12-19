"""Prints the client's policy pages and the world's tool schemas, for writing the mold."""
import json, sys, glob, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient
run = sys.argv[1]
o = json.load(open(glob.glob(f"state/orders/{run}*order-1.json")[0], encoding="utf8"))
w = o["args"]["world"]
c = McpClient(w["mcp_url"], w["factory_token"], name="dump")
def un(r):
    d = r.get("data", r) if isinstance(r, dict) else r
    return d.get("response", d) if isinstance(d, dict) else d
pages = un(c.call("policy_list", {}))
out = {"policy_list": pages, "pages": {}}
items = pages.get("pages", pages) if isinstance(pages, dict) else pages
for p in items or []:
    k = (p.get("page_id") or p.get("id") or p.get("page") or p.get("slug")) if isinstance(p, dict) else p
    out["pages"][k] = un(c.call("policy_read", {"page_id": k}))
out["tools"] = [{"name": t["name"], "desc": t.get("description", "")[:300], "props": t.get("inputSchema", {}).get("properties", {}), "req": t.get("inputSchema", {}).get("required", [])} for t in c.list_tools()]
os.makedirs("conversations", exist_ok=True)
json.dump(out, open(f"conversations/{run}_world.json", "w", encoding="utf8"), indent=1)
print(json.dumps(out["pages"], indent=1)[:12000])
