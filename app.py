#!/usr/bin/env python3
"""Di-Structure web service: runs the RC Studio design engine headless (no GUI needed).
Endpoints
  GET  /                 upload page (drop an .ifc / .rcs, or describe a building)
  POST /rc/import?name=  raw .ifc or .rcs body -> design summary + project
  POST /rc/idea          {"text": "3 storey office 24 x 15 m ..."} -> design summary + project
  GET  /health           liveness probe for Render
  POST /rc/typical       body {"nx":3,"ny":2,"sx":5,"sy":5,"storeys":2,"code":"BS 8110-1:1997"}  -> design summary
  POST /rc/design        body = an RC Studio project file (JSON)                                    -> design summary
  POST /rc/report        same bodies as above                                                        -> PDF calculation report
Python standard library only.
"""
import importlib.util, json, os, sys, tempfile, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.argv = [sys.argv[0]]
spec = importlib.util.spec_from_file_location("rc_studio", os.path.join(HERE, "rc_studio.py"))
rc = importlib.util.module_from_spec(spec)
sys.modules["rc_studio"] = rc
spec.loader.exec_module(rc)

MAX_BODY = 40 * 1024 * 1024
_steel = [None]

def steel():
    if _steel[0] is None:
        import steel_web
        _steel[0] = steel_web
    return _steel[0]

STEEL_PAGE = open(os.path.join(HERE, "steel.html"), encoding="utf-8").read() if os.path.exists(os.path.join(HERE, "steel.html")) else "<h1>Steel frame</h1>"

def make_project(body):
    if "project" in body and isinstance(body["project"], dict):
        body = body["project"]
    if "nx" in body or "typical" in body or not body:
        t = body.get("typical", body)
        pr = rc.Project()
        if t.get("code"):
            pr.s["code"] = t["code"]
        rc.typical_building(pr, int(t.get("nx", 3)), int(t.get("ny", 2)), float(t.get("sx", 5.0)), float(t.get("sy", 4.5)), int(t.get("storeys", 2)))
        return pr
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(body, f)
        p = f.name
    try:
        return rc.Project.load(p)
    finally:
        os.unlink(p)

def design(pr):
    rc.run_design(pr, True)
    s = rc.summarise(pr)
    members = []
    for eid, r in pr.results.items():
        e = pr.get(eid)
        members.append(dict(id=eid, kind=r.get("kind"), label=(pr.label_for(e) if e is not None else str(eid)), util=round(float(r["util"]), 3), ok=bool(r["ok"] and r["util"] <= 1.0)))
    members.sort(key=lambda m: -m["util"])
    return dict(code=pr.s["code"], summary={k: v for k, v in s.items() if isinstance(v, (int, float, str, bool))}, members=members)

def project_json(pr):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "m.rcs")
        pr.save(p)
        return json.load(open(p))

def import_bytes(name, data):
    """Upload -> (project, message). IFC is read directly; an RC Studio project (.rcs / .json) is loaded as is."""
    n = name.lower()
    pr = rc.Project()
    if n.endswith(".ifc"):
        cnt, msg = rc.ifc_import(pr, data.decode("utf-8", "ignore"))
        if cnt is None:
            raise ValueError(msg)
        return pr, msg
    if n.endswith((".rcs", ".json")):
        return make_project(json.loads(data.decode("utf-8"))), "Project loaded."
    raise ValueError("Upload an .ifc (Revit / ArchiCAD export) or an RC Studio .rcs project. DWG/RVT must be exported to IFC first.")

def idea_project(text):
    pr = rc.Project()
    p, msg = rc.build_idea(pr, text)
    if p is None:
        raise ValueError(msg)
    return pr, msg

PAGE = open(os.path.join(HERE, "upload.html"), encoding="utf-8").read() if os.path.exists(os.path.join(HERE, "upload.html")) else "<h1>Di-Structure</h1>"

class H(BaseHTTPRequestHandler):
    server_version = "DiStructure/1.0"

    def _send(self, code, payload, ctype="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._send(200, {"status": "ok"})
        if self.path.startswith("/steel/options"):
            return self._send(200, steel().options())
        if self.path.rstrip("/") == "/steel":
            return self._send(200, STEEL_PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if self.path in ("/", "/upload", "/index.html"):
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        self._send(200, {"service": "Di-Structure", "build": rc.BUILD, "endpoints": ["/steel", "/steel/analyse", "/steel/model", "/steel/report", "/health", "/rc/typical", "/rc/design", "/rc/report"],
                         "codes": len(rc.CODES), "note": "Design results are for checking only - verify against the adopted code before issue."})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"error": "body too large"})
            self.raw = self.rfile.read(n)
            if self.path.startswith("/steel/"):
                b = json.loads(self.raw or b"{}")
                if self.path.startswith("/steel/analyse"):
                    return self._send(200, steel().summary(b))
                if self.path.startswith("/steel/model"):
                    return self._send(200, steel().model_svg(b, float(b.get("az", -38)), float(b.get("el", 20)), b.get("mode", "shaded")).encode(), "image/svg+xml")
                if self.path.startswith("/steel/report"):
                    return self._send(200, steel().report_pdf(b), "application/pdf")
            body = {} if self.path.startswith("/rc/import") else json.loads(self.raw or b"{}")
            if self.path.startswith("/rc/import"):
                from urllib.parse import urlparse, parse_qs
                name = (parse_qs(urlparse(self.path).query).get("name") or ["model.ifc"])[0]
                pr, msg = import_bytes(name, self.raw)
                out = design(pr)
                out.update(message=msg, project=project_json(pr))
                return self._send(200, out)
            if self.path.startswith("/rc/idea"):
                pr, msg = idea_project(str(body.get("text", "")))
                out = design(pr)
                out.update(message=msg, project=project_json(pr))
                return self._send(200, out)
            if self.path.startswith("/rc/typical") or self.path.startswith("/rc/design"):
                return self._send(200, design(make_project(body)))
            if self.path.startswith("/rc/report"):
                pr = make_project(body)
                rc.run_design(pr, True)
                with tempfile.TemporaryDirectory() as d:
                    p = os.path.join(d, "report.pdf")
                    rc.report_pdf(pr, p)
                    return self._send(200, open(p, "rb").read(), "application/pdf")
            self._send(404, {"error": "unknown endpoint"})
        except Exception as ex:
            traceback.print_exc()
            self._send(400, {"error": f"{type(ex).__name__}: {ex}"})

    def log_message(self, fmt, *a):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % a))

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    print(f"Di-Structure listening on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
