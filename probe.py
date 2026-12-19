import json, sys, glob, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient
run = sys.argv[1]
o = json.load(open(glob.glob(f"state/orders/{run}*order-1.json")[0], encoding="utf8"))
w = o["args"]["world"]
c = McpClient(w["mcp_url"], w["factory_token"], name="probe", timeout=40)
for tool, args in json.loads(sys.argv[2]):
    try:
        r = c.call(tool, args); d = r.get("data", r)
        print(tool, json.dumps(args), "->", json.dumps(d.get("response", d))[:700])
    except Exception as e:
        print(tool, json.dumps(args), "ERR", repr(e)[:150])
