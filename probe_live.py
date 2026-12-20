import json, sys, glob, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient
run = sys.argv[1]
p = json.load(open(glob.glob(f"state/products/{run}*")[0], encoding="utf8"))
w = p["world"]
c = McpClient(w["mcp_url"], w["app_token"], name="probe", timeout=30)
for tool, args in json.loads(sys.argv[2]):
    try:
        r = c.call(tool, args); d = r.get("data", r)
        print(tool, json.dumps(args), "->", json.dumps(d.get("response", d))[:600])
    except Exception as e:
        print(tool, json.dumps(args), "ERR", repr(e)[:150])
