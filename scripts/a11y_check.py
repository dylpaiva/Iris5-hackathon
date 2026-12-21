#!/usr/bin/env python3
"""Run axe-core (WCAG 2.1 A/AA rules) against BRIDGE's three screens, light and dark.

    npm i --prefix /tmp/axe axe-core@4
    python scripts/a11y_check.py http://127.0.0.1:8000 /tmp/axe/node_modules/axe-core/axe.min.js
"""
import json
import os
import sys
import urllib.request

from playwright.sync_api import sync_playwright

BASE = sys.argv[1]
AXE = open(sys.argv[2]).read()


def join(role, name):
    req = urllib.request.Request(f"{BASE}/api/rooms/a11y/join", data=json.dumps({"name": name, "role": role, "access_code": os.environ.get("BRIDGE_ACCESS_CODE", "")}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    d = json.load(urllib.request.urlopen(req))
    return d["participant"]["id"], d["token"]


sig_id, sig_tok = join("signer", "Axe Signer")
brl_id, brl_tok = join("braille", "Axe Reader")
pages = {"home": ("/", None), "signer": (f"/signer?room=a11y&pid={sig_id}", (sig_id, sig_tok)),
         "braille": (f"/braille?room=a11y&pid={brl_id}", (brl_id, brl_tok)),
         "board": ("/board?room=a11y", (brl_id, brl_tok))}
total = 0
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    for scheme in ("light", "dark"):
        ctx = b.new_context(color_scheme=scheme, permissions=["camera"], bypass_csp=True)  # to inject axe
        for name, (path, sess) in pages.items():
            pg = ctx.new_page()
            if sess:
                pg.add_init_script(f"sessionStorage.setItem('bridge.session', JSON.stringify({{room: 'a11y', pid: '{sess[0]}', token: '{sess[1]}'}}))")
            pg.goto(BASE + path)
            pg.wait_for_timeout(1500)
            pg.add_script_tag(content=AXE)
            res = pg.evaluate("""async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','best-practice']}})).violations
                .map(v => ({id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.slice(0,3).map(n => n.target.join(' ') + ' :: ' + (n.failureSummary||'').split('\\n')[1])}))""")
            total += len(res)
            print(f"[{scheme}] {name}: {len(res)} violation(s)")
            for v in res:
                print(f"   - {v['impact']}: {v['id']} — {v['help']}")
                for n in v["nodes"]:
                    print(f"       {n}")
            pg.close()
    b.close()
sys.exit(1 if total else 0)
