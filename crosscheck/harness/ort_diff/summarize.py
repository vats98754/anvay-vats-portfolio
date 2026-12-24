"""Aggregate results/ort_diff/*.jsonl into a coverage table (one row per family x verdict) and list faults."""
import glob, json, os, collections
d = os.path.join(os.path.dirname(__file__), "..", "..", "results", "ort_diff")
rows = {}
faults = collections.defaultdict(set)
tight = {}
for f in sorted(glob.glob(os.path.join(d, "*.jsonl"))):
    per_case = collections.defaultdict(list)
    for l in open(f):
        r = json.loads(l)
        per_case[r["case"]].append(r["verdict"])
        for s in r.get("settings", {}).values():
            for o in s.get("outputs", []):
                if o["verdict"] != "FAULT" and o["max_err_over_det"] == o["max_err_over_det"]:
                    fam = r["case"].split("-")[0]
                    tight[fam] = max(tight.get(fam, 0), o["max_err_over_det"])
    for cid, vs in per_case.items():
        fam = cid.split("-")[0]
        v = "FAULT(all seeds)" if all(x == "FAULT" for x in vs) else ("FAULT(some seeds)" if "FAULT" in vs else
             "XSET" if "XSET" in vs else "ERROR(rejected)" if all(x == "ERROR" for x in vs) else
             "HARNESS_ERROR" if "HARNESS_ERROR" in vs else "suspect" if "suspect" in vs else "ok")
        rows.setdefault(fam, collections.Counter())[v] += 1
        if v.startswith("FAULT"):
            faults[fam].add(cid)
cols = ["ok", "suspect", "ERROR(rejected)", "XSET", "FAULT(some seeds)", "FAULT(all seeds)", "HARNESS_ERROR"]
print("| family | cases | " + " | ".join(cols) + " | max err/bound among passing |")
print("|---|---|" + "---|" * len(cols) + "---|")
for fam, c in sorted(rows.items()):
    print(f"| {fam} | {sum(c.values())} | " + " | ".join(str(c.get(k, 0)) for k in cols) + f" | {tight.get(fam, 0):.3g} |")
print()
for fam, cs in faults.items():
    print(fam, len(cs), "faulting cases, e.g.", sorted(cs)[:4])
