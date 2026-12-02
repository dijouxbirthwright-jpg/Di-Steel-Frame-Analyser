"""Web layer for the portal-frame analyser: JSON in, results / report PDF / 3D SVG out. Headless (no tkinter needed)."""
import dataclasses, importlib.util, math, os, sys, tempfile
from dataclasses import replace

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("steel_frame_analyser", os.path.join(HERE, "steel_frame_analyser.py"))
sf = importlib.util.module_from_spec(_spec)
sys.modules["steel_frame_analyser"] = sf
_argv = sys.argv
sys.argv = [sys.argv[0]]
_spec.loader.exec_module(sf)
sys.argv = _argv

LIB = sf.Library(os.path.join(tempfile.gettempdir(), "di_structure_lib.json"))
_FIELDS = {f.name: f for f in dataclasses.fields(sf.FrameInput)}
_SKIP = {"extra", "nodal"}


def options():
    steel = [r["name"] for r in LIB.data.get("steel_sections", [])]
    return {
        "sections": steel,
        "purlins": [r["name"] for r in LIB.data.get("purlins", [])],
        "materials": LIB.material_names("steel"),
        "codes": LIB.code_names(),
        "cladding": [r["name"] for r in LIB.data.get("cladding", [])],
        "templates": list(sf.report_templates()),
        "finishes": list(sf.FINISHES),
        "element_categories": sf.ELEM_CATS,
        "element_styles": sf.elem_styles_load(),
    }


def make_input(body):
    kw = {}
    for k, v in (body or {}).items():
        f = _FIELDS.get(k)
        if f is None or k in _SKIP or v in (None, ""):
            continue
        t = f.type if isinstance(f.type, str) else getattr(f.type, "__name__", "")
        try:
            if "int" in str(t) and "float" not in str(t):
                kw[k] = int(float(v))
            elif "float" in str(t):
                kw[k] = float(v)
            elif "bool" in str(t):
                kw[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            else:
                kw[k] = str(v)
        except (TypeError, ValueError):
            raise ValueError(f"'{k}' is not a valid value: {v!r}")
    inp = sf.FrameInput(**kw)
    steel_mats = LIB.material_names("steel")
    if inp.col_sec and not inp.col_mat and steel_mats:
        inp.col_mat = steel_mats[0]
    if inp.raf_sec and not inp.raf_mat and steel_mats:
        inp.raf_mat = steel_mats[0]
    if not inp.purlin_sec and LIB.data.get("purlins"):
        inp.purlin_sec = LIB.data["purlins"][min(3, len(LIB.data["purlins"]) - 1)]["name"]
    inp = sf.cli_design_sections(inp, LIB)
    inp.validate()
    return inp


def run(body):
    inp = make_input(body)
    cases = sf.analyze_cases(inp, LIB)
    res = cases[0].res
    checks = sf.check_members(LIB, inp, cases)
    try:
        rc = sf.rc_designs(LIB, inp, cases)
    except Exception:
        rc = [None] * 4
    try:
        conn = sf.apply_conn_overrides(sf.frame_connections(cases, LIB), {})
    except Exception:
        conn = {}
    vd = sf.verdicts(res, cases, checks, LIB, rc, conn)
    return inp, cases, res, checks, rc, conn, vd


def summary(body):
    inp, cases, res, checks, rc, conn, vd = run(body)
    members = []
    for mc in checks:
        r = max(mc.ratios.get("interaction", 0.0), mc.ratios.get("shear", 0.0))
        members.append(dict(member=mc.member, used=round(float(r), 3), ok=r <= 1.0, governing=mc.gov_case, ratios={k: round(float(v), 3) for k, v in mc.ratios.items()}))
    members.sort(key=lambda m: -m["used"])
    return dict(units=inp.units, code=inp.code, members=members,
                checks=[dict(key=k, label=v.label, status=v.status, ratio=round(float(v.ratio), 3), text=v.text) for k, v in vd.items()],
                connections={k: dict(status=c["status"], ratio=round(float(c["ratio"]), 3), title=c["title"]) for k, c in conn.items()},
                governing=max([m["used"] for m in members] or [0.0]))


def _style(body):
    st = body.get("element_style")
    sf.ELEM_STYLE.clear()
    if isinstance(st, dict):
        sf.ELEM_STYLE.update({k: v for k, v in st.items() if k in sf.ELEM_CATS})
    elif isinstance(st, str):
        sf.ELEM_STYLE.update(sf.elem_styles_load().get(st, {}))
    sf.CUR_CLAD.clear()
    cl = body.get("cladding")
    if isinstance(cl, dict):
        sf.CUR_CLAD.update({k: v for k, v in cl.items() if k in ("roof", "wall")})
    sf.set_finish(body.get("finish") or "Layer colour (default)")


def model_svg(body, az=-38.0, el=20.0, mode="shaded"):
    inp, cases, res, checks, rc, conn, vd = run(body)
    _style(body)
    prims = sf.scene_prims(sf.hero_scene(res.model, LIB), math.radians(az), math.radians(el), 1000, 640, mode, False)
    prims, w, h = sf.crop_prims(prims, 1000, 640, 14.0)
    return sf.prims_to_svg(prims, w, h)


def report_pdf(body):
    inp, cases, res, checks, rc, conn, vd = run(body)
    _style(body)
    T = sf.report_templates()
    name = body.get("template") or "Consulting calculation package (full, with nomenclature)"
    o = replace(T.get(name) or next(iter(T.values())), project=body.get("project", "Portal frame"), client=body.get("client", ""), engineer=body.get("engineer", ""),
                checker=body.get("checker", ""), rev=str(body.get("rev", "0")), firm=body.get("firm", ""), title=body.get("title", "Portal frame analysis"))
    if body.get("scheme"):
        o = sf.apply_scheme(o, body["scheme"])
    html = sf.build_report(res, LIB, checks, [], o, vd=vd, rc=rc, conn=conn, vector=True)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "r.pdf")
        sf.save_report_pdf(html, o, p)
        return open(p, "rb").read()
