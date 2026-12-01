"""VAL-17 measurement (read-only): which valued names have a split / bonus /
consolidation dated AFTER the period end of the statements their valuation is
built from. (What the app's own valuation record reads for them is
records.py.)

Sources: the committed statements zip (fetched 2026-08-09), the committed
corporate-actions file (to 2026-08-09) and NSE's corporate-actions API for
1 Apr - 31 Dec 2026 (fetched 2026-11-30; its ratio-action rows are saved
beside this script). Run from anywhere: python research/val17_split_basis_2026-11-30/measure.py
Never touches the app's state directory."""
import json, pathlib, sys, zipfile
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from trading import corporate_actions as ca
from trading.valuation import snapshot as SN

HERE = pathlib.Path(__file__).resolve().parent
z = zipfile.ZipFile(ROOT / "data" / "fundamentals_yf_statements_2026-08-09.zip")
files = [n for n in z.namelist() if not n.endswith("/")]
# the zip's own layout decides the symbol list - printed so it can be checked
sample = files[:5]
symbols = sorted({pathlib.PurePosixPath(n).name.rsplit("_", 1)[0] if "_" in pathlib.PurePosixPath(n).name
                  else pathlib.PurePosixPath(n).stem for n in files})
print("zip files:", len(files), "sample:", sample)

# the 50 raw NSE rows that parse to a ratio action (of 1,760 in the full response;
# the full response is not committed - see README.md for the URL)
nse_rows = json.loads((HERE / "nse_ca_ratio_rows_2026-04-01_2026-12-31.json").read_text())
nse_by_sym = {}
for r in nse_rows:
    nse_by_sym.setdefault(str(r.get("symbol") or "").strip().upper(), []).append({**r, "source": "nse_api"})

out = []
valued = no_period = 0
for sym in symbols:
    t = sym + ".NS"
    try:
        sn = SN.snapshot(t)
    except Exception as e:                       # noqa: BLE001
        continue
    pe = sn.get("period_end")
    if not pe:
        no_period += 1
        continue
    valued += 1
    raw = ca.committed_rows(sym) + nse_by_sym.get(sym.upper(), [])
    acts = [a for a in ca.parse_rows(raw) if a["symbol"] == sym.upper()
            and a["kind"].split("+")[0] in ca.APPLIED_KINDS and a.get("ratio")
            and a["ex_date"] > str(pe)[:10]]
    seen = set(); uniq = []
    for a in acts:
        if ca.ca_key(a) not in seen:
            seen.add(ca.ca_key(a)); uniq.append(a)
    if uniq:
        f = sn.get("fields") or {}
        val = lambda k: (f.get(k) or {}).get("value") if isinstance(f.get(k), dict) else f.get(k)
        out.append({"symbol": sym, "period_end": str(pe)[:10],
                    "actions": [{"ex_date": a["ex_date"], "kind": a["kind"], "ratio": a["ratio"],
                                 "subject": a["subject"][:70], "source": a.get("source", "")} for a in uniq],
                    "basic_eps": val("basic_eps"), "basic_shares_avg": val("basic_shares_avg"),
                    "shares_outstanding": val("shares_outstanding"),
                    "net_income": val("net_income"), "equity": val("equity")})
print("symbols in the zip:", len(symbols), " with a statement period:", valued, " without:", no_period)
print("valued names with an action AFTER their statement period end:", len(out))
for r in out:
    print(json.dumps(r, default=str))
(HERE / "affected.json").write_text(json.dumps(out, default=str, indent=1))
