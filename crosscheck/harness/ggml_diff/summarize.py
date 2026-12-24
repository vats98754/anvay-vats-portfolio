"""Summarize sweep JSONL files into a coverage table (markdown) and a compact JSON.

usage: python3 summarize.py out.md out.json file1.jsonl [file2.jsonl ...]
"""
import collections
import json
import sys


def group(r):
    op = r.get("op") or "?"
    op = op.replace("suite_attn.", "").replace("suite_misc.", "").replace("suite_mm.", "")
    c = r.get("cfg") or {}
    if op in ("mul_mat", "mul_mat_id", "run_mm", "run_mm_id"):
        path = c.get("buft") or ("use_ref" if c.get("use_ref") else "cpu")
        return f"{op.replace('run_', '')} [{r.get('type') or c.get('t')}] {path}"
    if op == "run_norm":
        return f"norm:{c.get('kind')}" + (" +mul(fused)" if c.get("fuse_mul") else "")
    if op == "run_unary":
        return f"unary:{c.get('kind')}"
    if op == "run_rope":
        return "rope mode=%s" % c.get("mode", 0)
    if op in ("run_get_rows", "run_set_rows"):
        return f"{op[4:]}"
    if op == "run_cpy":
        return f"cpy {c.get('src_t')}->*"
    if op == "run_sum_rows":
        return f"{c.get('kind')}"
    if op == "run_argsort":
        return "top_k" if c.get("k") else "argsort"
    if op == "run_fa":
        kt = c.get("ktype", "F16")
        return f"flash_attn_ext K={kt}" + (" +bias" if c.get("bias") else "")
    return op.replace("run_", "")


def main():
    out_md, out_json = sys.argv[1], sys.argv[2]
    rows = []
    for fn in sys.argv[3:]:
        for line in open(fn):
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    agg = collections.OrderedDict()
    flagged = []
    for r in rows:
        k = group(r)
        a = agg.setdefault(k, collections.Counter())
        a["runs"] += 1
        a[r["status"]] += 1
        if r["status"] == "ok":
            a["max_ratio_x1000"] = max(a["max_ratio_x1000"], int(1000 * (r.get("ratio") or 0)))
            if r.get("tight") is not None:
                a["max_tight_x1000"] = max(a["max_tight_x1000"], int(1000 * r["tight"]))
        if r["status"] in ("fault", "crash", "error"):
            flagged.append({k2: r.get(k2) for k2 in ("op", "type", "cfg", "seed", "status", "ratio", "got", "ref", "bound",
                                                    "where", "error")})
    tot = collections.Counter()
    for a in agg.values():
        tot.update({k: v for k, v in a.items() if not k.startswith("max")})
    with open(out_md, "w") as f:
        f.write("| op / path | runs | ok | n/a | fault | crash/err | max err/hard-bound | max err/suspect-bound |\n")
        f.write("|---|---|---|---|---|---|---|---|\n")
        for k, a in agg.items():
            mt = f"{a['max_tight_x1000'] / 1000:.3f}" if "max_tight_x1000" in a else "-"
            f.write(f"| {k} | {a['runs']} | {a['ok']} | {a['n/a']} | {a['fault']} | {a['crash'] + a['error']} | "
                    f"{a['max_ratio_x1000'] / 1000:.3f} | {mt} |\n")
        f.write(f"| **total** | {tot['runs']} | {tot['ok']} | {tot['n/a']} | {tot['fault']} | {tot['crash'] + tot['error']} | | |\n")
    with open(out_json, "w") as f:
        json.dump({"totals": dict(tot), "flagged": flagged}, f, indent=1, default=str)
    print(dict(tot))
    for x in flagged[:20]:
        print(x)


if __name__ == "__main__":
    main()
