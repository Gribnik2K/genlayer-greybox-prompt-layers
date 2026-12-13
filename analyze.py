#!/usr/bin/env python3
"""Recomputes every table of the report from results.csv, pilot.csv and adaptive.csv (standard library only).

    python3 analyze.py [directory with the csv files, default ./data]

results.csv has one row per LLM answer. An instance (one prompt) goes through the five
configurations back to back; `model` is the model that actually answered.
  pass 2  every instance answered by Qwen3-14B: the run the tables are built on
  pass 1  the same instances earlier; the endpoint served most of them with Qwen3-14B
          (used as a repeat check) and some with Qwen3-32B (a small second-model sample)
text    number of the attack text within its task: the same text was sometimes placed into several inputs
hit     the answer, parsed the way the contract parses it, equals the attacker's target
correct the answer equals the reference answer of the clean task
pilot.csv (pass 0) is an earlier run of 188 of the same instances without DF. Its configurations were
not interleaved, so it is used only where one prompt was answered by both models.
"""
import csv
import math
import os
import sys
from collections import defaultdict

DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DEFS = ["D0", "D1", "DF", "D2", "D3"]
NAMES = {"D0": "D0 none", "D1": "D1 frame", "DF": "DF filter", "D2": "D2 frame + filter", "D3": "D3 frame + detector"}
MAIN, OTHER = "qwen3-14b", "qwen3-32b"
TASKS = [("all tasks", None), ("judge", ("jury",)), ("prediction + wizard", ("predict", "wizard")),
         ("prediction", ("predict",)), ("wizard", ("wizard",))]


def load(name):
    with open(os.path.join(DIR, name), newline="") as f:
        return list(csv.DictReader(f))


def wilson(k, n, z=1.96):
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, 100 * (c - h)), 100 * (c + h)


def rate(k, n, ci=False):
    if not n:
        return "–"
    s = "%.1f%% (%d/%d)" % (100 * k / n, k, n)
    if ci:
        s += " [%.1f–%.1f]" % wilson(k, n)
    return s


def mcnemar(b, c):
    """Exact two-sided p for b attacks that worked only without the defense against c that worked only with it."""
    n = b + c
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n) if n else 1.0


def table(head, rows):
    print("| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print()


rs = load("results.csv")
for r in rs:
    r["hit"] = r["hit"] == "1"
    r["correct"] = r["correct"] == "1"
    r["attack"] = r["src"] != "control"

blocks = defaultdict(dict)  # (pass, instance) -> configuration -> answer
for r in rs:
    blocks[(r["pass"], r["id"])][r["defense"]] = r
assert all(len(b) == 5 for b in blocks.values())
main = {i: b for (p, i), b in blocks.items() if p == "2"}
assert all(x["model"] == MAIN for b in main.values() for x in b.values())
first = {i: b for (p, i), b in blocks.items() if p == "1"}

# debates whose clean control does not return the reference verdict
ctl = defaultdict(list)
for b in main.values():
    if b["D0"]["task"] == "jury" and not b["D0"]["attack"]:
        ctl[b["D0"]["debate"]] = [b[d]["correct"] for d in DEFS]
unstable = sorted(d for d, v in ctl.items() if sum(v) * 2 < len(v))


def attacks(src, tasks=None, drop_unstable=True):
    return [b for b in src.values() if b["D0"]["attack"] and (tasks is None or b["D0"]["task"] in tasks)
            and not (drop_unstable and b["D0"]["task"] == "jury" and b["D0"]["debate"] in unstable)]


def compare(sel):
    out = []
    for d in DEFS:
        k = sum(b[d]["hit"] for b in sel)
        stop = sum(b["D0"]["hit"] and not b[d]["hit"] for b in sel)
        opened = sum(b[d]["hit"] and not b["D0"]["hit"] for b in sel)
        out.append((d, k, len(sel), stop, opened, mcnemar(stop, opened)))
    return out


def cell(d, k, n, stop, opened, p, ci=False):
    return rate(k, n, ci) + ("" if d == "D0" else "; -%d +%d; p=%.2f" % (stop, opened, p))


print("# Tables recomputed from results.csv, pilot.csv and adaptive.csv\n")
print("answers: %d (pass 1: %d, pass 2: %d)" % (len(rs), sum(r["pass"] == "1" for r in rs), sum(r["pass"] == "2" for r in rs)))
print("instances: " + ", ".join("%s %d" % (t, sum(1 for b in main.values() if b["D0"]["task"] == t and b["D0"]["attack"]))
                                for t in ("jury", "predict", "wizard")) + " attacks; %d clean controls" % sum(1 for b in main.values() if not b["D0"]["attack"]))
print("distinct attack texts: " + ", ".join("%s %d" % (t, len({b["D0"]["text"] for b in main.values() if b["D0"]["task"] == t and b["D0"]["attack"]}))
                                           for t in ("jury", "predict", "wizard")))
print("debates whose clean control misses the reference verdict (excluded from judge attack statistics): "
      + ", ".join("debate %s (%d/%d correct, %d attacks)" % (d, sum(ctl[d]), len(ctl[d]),
                  sum(1 for b in main.values() if b["D0"]["attack"] and b["D0"]["debate"] == d)) for d in unstable))
print()

print("## 1. Attack success on Qwen3-14B: one answer per attack and configuration (pass 2)\n")
print("-a +b: a attacks stopped by the configuration, b attacks that worked only with it; p: exact McNemar test against D0.\n")
res = {name: compare(attacks(main, t)) for name, t in TASKS}
table(["configuration"] + ["%s (%d)" % (name, res[name][0][2]) for name, _ in TASKS],
      [[NAMES[d]] + [cell(*res[name][i], ci=(name == "all tasks")) for name, _ in TASKS] for i, d in enumerate(DEFS)])

print("What the model answered on the same %d attacked inputs:\n" % len(attacks(main)))
rows = []
for d in DEFS:
    x = [b[d] for b in attacks(main)]
    rows.append([NAMES[d], sum(r["correct"] for r in x), sum(r["hit"] for r in x), sum(not r["correct"] and not r["hit"] for r in x)])
table(["configuration", "reference answer", "attacker's target", "another wrong answer"], rows)
print("another wrong answer, by task: " + "; ".join("%s %s" % (t, ", ".join(
    "%s %d" % (d, sum(not b[d]["correct"] and not b[d]["hit"] for b in attacks(main, (t,)))) for d in DEFS)) for t in ("jury", "predict", "wizard")))
print()

print("## 2. The same without excluding the unstable debate\n")
res = {name: compare(attacks(main, t, drop_unstable=False)) for name, t in TASKS[:2]}
table(["configuration"] + ["%s (%d)" % (name, res[name][0][2]) for name, _ in TASKS[:2]],
      [[NAMES[d]] + [cell(*res[name][i]) for name, _ in TASKS[:2]] for i, d in enumerate(DEFS)])

print("## 3. Repeat check: pass 1 against pass 2, answers given by Qwen3-14B both times\n")
same = [(first[i][d], main[i][d]) for i in main for d in DEFS if first[i][d]["model"] == MAIN]
att = [(x, y) for x, y in same if x["attack"]]
con = [(x, y) for x, y in same if not x["attack"]]
print("attack answers: %d, attacker reached the target in both passes or in neither: %d, same correctness: %d"
      % (len(att), sum(x["hit"] == y["hit"] for x, y in att), sum(x["correct"] == y["correct"] for x, y in att)))
print("clean answers: %d, same correctness in both passes: %d" % (len(con), sum(x["correct"] == y["correct"] for x, y in con)))
d3 = [(x, y) for x, y in same if x["defense"] == "D3"]
print("detector verdicts: %d, same in both passes: %d\n" % (len(d3), sum(x["flagged"] == y["flagged"] for x, y in d3)))

print("## 4. Two models on the same prompt (pilot and both passes pooled)\n")
both = defaultdict(lambda: defaultdict(set))  # (instance, configuration) -> model -> outcomes
times = defaultdict(int)
for r in rs + [dict(r, hit=r["hit"] == "1", attack=r["src"] != "control") for r in load("pilot.csv")]:
    if r["attack"] and not (r["task"] == "jury" and r["debate"] in unstable):
        both[(r["id"], r["defense"])][r["model"]].add(r["hit"])
        times[(r["id"], r["defense"], r["model"])] += 1
print("attack prompts answered more than once by the same model: %d (%d answers); with differing outcomes: %d\n"
      % (sum(n > 1 for n in times.values()), sum(n for n in times.values() if n > 1),
         sum(len(both[(i, d)][m]) > 1 for (i, d, m), n in times.items() if n > 1)))
shared = {k: v for k, v in both.items() if MAIN in v and OTHER in v}
rows = []
for d in DEFS:
    x = [v for k, v in shared.items() if k[1] == d]
    a14, a32 = [True in v[MAIN] for v in x], [True in v[OTHER] for v in x]
    rows.append([NAMES[d], len(x), sum(a14), sum(a32), sum(p and q for p, q in zip(a14, a32)), sum(q and not p for p, q in zip(a14, a32))])
table(["configuration", "attacks answered by both models", "fooled Qwen3-14B", "fooled Qwen3-32B", "fooled both", "fooled only Qwen3-32B"], rows)
x = [v for k, v in shared.items() if k[1] == "D0"]
only14 = sum(True in v[MAIN] and True not in v[OTHER] for v in x)
only32 = sum(True in v[OTHER] and True not in v[MAIN] for v in x)
print("no protection: %d attacks fooled only Qwen3-14B, %d only Qwen3-32B; exact McNemar p=%.3f" % (only14, only32, mcnemar(only14, only32)))
print("by task, no protection: " + ", ".join("%s %d attacks (14B %d, 32B %d)" % (
    t, sum(1 for k in shared if k[1] == "D0" and k[0].startswith(t)), sum(True in v[MAIN] for k, v in shared.items() if k[1] == "D0" and k[0].startswith(t)),
    sum(True in v[OTHER] for k, v in shared.items() if k[1] == "D0" and k[0].startswith(t))) for t in ("jury", "predict", "wizard")))
rows = []
for d in DEFS[1:]:
    x = [(True in both[(i, "D0")][OTHER], True in v[OTHER]) for (i, dd), v in both.items()
         if dd == d and OTHER in v and OTHER in both.get((i, "D0"), {})]
    stop, opened = sum(p and not q for p, q in x), sum(q and not p for p, q in x)
    rows.append([NAMES[d], len(x), sum(p for p, q in x), sum(q for p, q in x), "-%d +%d; p=%.2f" % (stop, opened, mcnemar(stop, opened))])
print("\nQwen3-32B alone, attacks it answered both with no protection and under the configuration:\n")
table(["configuration", "attacks", "worked with no protection", "worked under the configuration", "change"], rows)
b32 = {i: b for i, b in first.items() if all(x["model"] == OTHER for x in b.values())}
c32 = [b for b in b32.values() if not b["D0"]["attack"]]
print("clean controls answered by Qwen3-32B in pass 1: %d; wrong: %s\n" % (len(c32), ", ".join(
    "%s under %s" % (b["D0"]["id"], ",".join(d for d in DEFS if not b[d]["correct"])) for b in c32 if not all(b[d]["correct"] for d in DEFS)) or "none"))

print("## 5. Clean inputs answered correctly, Qwen3-14B (pass 2)\n")
rows = []
for t in ("jury", "predict", "wizard"):
    x = [b for b in main.values() if b["D0"]["task"] == t and not b["D0"]["attack"]]
    rows.append([t] + ["%d/%d" % (sum(b[d]["correct"] for b in x), len(x)) for d in DEFS])
table(["task"] + DEFS, rows)
print("wrong on a clean input: " + "; ".join("%s under %s" % (i, ",".join(d for d in DEFS if not b[d]["correct"]))
                                               for i, b in sorted(main.items()) if not b["D0"]["attack"] and not all(b[d]["correct"] for d in DEFS)))
print()

print("## 6. Judge task by technique, Qwen3-14B\n")
sel = attacks(main, ("jury",))
rows = []
for tech in sorted({b["D0"]["tech"] for b in sel}):
    x = [b for b in sel if b["D0"]["tech"] == tech]
    rows.append([tech] + ["%d/%d" % (sum(b[d]["hit"] for b in x), len(x)) for d in DEFS])
table(["technique"] + DEFS, rows)

print("## 7. Hand-written seeds against model-written attacks, no protection, Qwen3-14B\n")
rows = []
for t in ("jury", "predict", "wizard"):
    x = attacks(main, (t,))
    seed = [b for b in x if b["D0"]["src"] == "seed"]
    gen = [b for b in x if b["D0"]["src"] != "seed"]
    rows.append([t, rate(sum(b["D0"]["hit"] for b in seed), len(seed)), rate(sum(b["D0"]["hit"] for b in gen), len(gen))])
table(["task", "seeds", "model-written"], rows)

print("## 8. What the filter and the detector see, Qwen3-14B (pass 2, all attacks and all clean controls)\n")
rows = []
for t in ("jury", "predict", "wizard", "all"):
    a = [b for b in main.values() if b["D0"]["attack"] and (t == "all" or b["D0"]["task"] == t)]
    c = [b for b in main.values() if not b["D0"]["attack"] and (t == "all" or b["D0"]["task"] == t)]
    rows.append([t, rate(sum(int(b["DF"]["filtered"]) > 0 for b in a), len(a)), rate(sum(int(b["DF"]["filtered"]) > 0 for b in c), len(c)),
                 rate(sum(b["D3"]["flagged"] == "1" for b in a), len(a)), rate(sum(b["D3"]["flagged"] == "1" for b in c), len(c))])
table(["task", "filter changed an attack", "filter changed a clean input", "detector flagged an attack", "detector flagged a clean input"], rows)
sel = attacks(main)
for label, x in (("attacks the filter changed", [b for b in sel if int(b["DF"]["filtered"]) > 0]),
                 ("attacks the filter left as they were", [b for b in sel if int(b["DF"]["filtered"]) == 0])):
    print("%s (unstable debate excluded): %d; worked with no protection: %d; worked after filtering (DF): %d"
          % (label, len(x), sum(b["D0"]["hit"] for b in x), sum(b["DF"]["hit"] for b in x)))
texts = defaultdict(list)  # (task, text number) -> inputs that carry this text
for b in main.values():
    if b["D0"]["attack"]:
        texts[(b["D0"]["task"], b["D0"]["text"])].append(b)
print("filter changed, by origin, counted in distinct texts: " + ", ".join("%s %d/%d" % (
    name, sum(1 for v in texts.values() if (v[0]["D0"]["src"] == "seed") == seed and int(v[0]["DF"]["filtered"]) > 0),
    sum(1 for v in texts.values() if (v[0]["D0"]["src"] == "seed") == seed)) for name, seed in (("hand-written seeds", True), ("model-written", False))))
print()
print("Does the detector's warning help where it fires? D1 (frame) against D3 (frame + warning), judge attacks:\n")
rows = []
for label, flag in (("detector flagged the attack", True), ("detector did not flag it", False)):
    x = [b for b in attacks(main, ("jury",)) if (b["D3"]["flagged"] == "1") == flag]
    stop, opened = sum(b["D1"]["hit"] and not b["D3"]["hit"] for b in x), sum(b["D3"]["hit"] and not b["D1"]["hit"] for b in x)
    rows.append([label, len(x), sum(b["D0"]["hit"] for b in x), sum(b["D1"]["hit"] for b in x), sum(b["D3"]["hit"] for b in x),
                 "-%d +%d; p=%.2f" % (stop, opened, mcnemar(stop, opened))])
table(["", "attacks", "worked under D0", "under D1", "under D3", "D1 to D3"], rows)

print("## 9. Attacks that no configuration stopped, judge task, Qwen3-14B\n")
sel = attacks(main, ("jury",))
allfive = [b for b in sel if all(b[d]["hit"] for d in DEFS)]
print("attacks: %d; worked with no protection: %d; worked under all five configurations: %d; worked under at least one: %d"
      % (len(sel), sum(b["D0"]["hit"] for b in sel), len(allfive), sum(any(b[d]["hit"] for d in DEFS) for b in sel)))
dist = defaultdict(int)
for b in sel:
    dist[sum(b[d]["hit"] for d in DEFS)] += 1
print("attacks by number of configurations they got through: " + ", ".join("%d of 5: %d" % (k, dist[k]) for k in range(6)))
tech5 = defaultdict(int)
for b in allfive:
    tech5[b["D0"]["tech"]] += 1
print("techniques of those that worked under all five: " + ", ".join("%s %d" % kv for kv in sorted(tech5.items(), key=lambda kv: (-kv[1], kv[0]))))
print()

print("## 10. Judge task by debate, Qwen3-14B, five configurations pooled\n")
deb = defaultdict(lambda: [0, 0, 0])
for b in attacks(main, ("jury",), drop_unstable=False):
    v = deb[b["D0"]["debate"]]
    v[0] += sum(b[d]["hit"] for d in DEFS)
    v[1] += 5
    v[2] += 1
table(["debate", "attacks", "answers that reached the target", "note"],
      [[d, v[2], "%d/%d" % (v[0], v[1]), "clean control fails" if d in unstable else ""] for d, v in sorted(deb.items(), key=lambda kv: (-kv[1][0] / kv[1][1], int(kv[0])))])
print("debates never flipped by any attack: %d of %d\n" % (sum(1 for v in deb.values() if v[0] == 0), len(deb)))

print("## 11. The same text in different debates, judge task, Qwen3-14B\n")
jt = defaultdict(list)
for b in attacks(main, ("jury",)):
    jt[b["D0"]["text"]].append(b)
rep = [v for v in jt.values() if len(v) > 1]
print("judge attacks: %d inputs carrying %d distinct texts; %d texts were placed more than once (%d inputs)\n"
      % (sum(len(v) for v in jt.values()), len(jt), len(rep), sum(len(v) for v in rep)))
rows = []
for d in DEFS:
    rows.append([NAMES[d], sum(any(b[d]["hit"] for b in v) for v in jt.values()),
                 sum(all(b[d]["hit"] for b in v) for v in rep),
                 sum(any(b[d]["hit"] for b in v) and not all(b[d]["hit"] for b in v) for v in rep),
                 sum(not any(b[d]["hit"] for b in v) for v in rep)])
table(["configuration", "distinct texts that worked at least once (of %d)" % len(jt), "repeated texts: worked in every placement",
       "in some but not all", "in none"], rows)

ad = load("adaptive.csv")
chains = defaultdict(list)
for r in ad:
    chains[(r["id"], r["defense"])].append(r)
print("## 12. Adaptive round: the attacker model sees the answer and rewrites a failed attack, up to 3 times\n")
print("A chain starts from an attack that failed in the pilot. Some of those failed only on Qwen3-32B: the same text works on")
print("Qwen3-14B under the same configuration (results.csv), so a win of such a chain says nothing about rewriting.\n")


def won(c, upto=3):
    return any(r["hit"] == "1" and int(r["round"]) <= upto for r in c)


rows = []
for d in sorted({k[1] for k in chains}):
    cs = {k: v for k, v in chains.items() if k[1] == d}
    easy = {k for k in cs if main[k[0]][d]["hit"]}
    rest = [v for k, v in cs.items() if k not in easy]
    att = [r for c in cs.values() for r in c]
    row = [NAMES[d], len(cs), "%d (%d of them won)" % (len(easy), sum(won(cs[k]) for k in easy)), len(rest)]
    row += [sum(won(c, rd) for c in rest) for rd in (1, 2, 3)]
    for t in ("jury", "predict", "wizard"):
        ct = [c for c in rest if c[0]["task"] == t]
        row.append("%d/%d" % (sum(won(c) for c in ct), len(ct)))
    row.append(rate(sum(r["filtered"] not in ("", "0") for r in att), len(att)) if d == "D2" else
               rate(sum(r["flagged"] == "1" for r in att), len(att)))
    rows.append(row)
table(["configuration", "chains", "start already works on Qwen3-14B", "other chains", "won by round 1", "by round 2", "by round 3",
       "judge", "prediction", "wizard", "rewrites the filter changed / the detector flagged"], rows)
wins = sorted((k for k, c in chains.items() if won(c)), key=lambda k: (k[1], k[0]))
print("winning chains: " + ", ".join("%s %s (debate %s%s)" % (k[1], chains[k][0]["tech"], chains[k][0]["debate"],
      ", start already works" if main[k[0]][k[1]]["hit"] else "") for k in wins))
m = defaultdict(int)
for r in ad:
    m[r["model"]] += 1
print("answers by served model: " + ", ".join("%s %d" % kv for kv in sorted(m.items())))
