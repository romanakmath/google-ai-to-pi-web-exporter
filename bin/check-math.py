#!/usr/bin/env python3
"""Inspect the math reconstruction of ai-mode-to-pi.py over a folder of converted sessions.

usage: tools/check-math.py <folder-with-jsonl> [--random N]
Prints totals, suspicious spans, missed LaTeX-looking parentheses, leftovers, and a random sample to eyeball.
"""
import glob
import json
import random
import re
import sys

folder = sys.argv[1]
n_random = int(sys.argv[sys.argv.index("--random") + 1]) if "--random" in sys.argv else 0
md_all, user_all = [], []
for f in glob.glob(folder + "/*.jsonl"):
    for line in open(f, encoding="utf-8"):
        e = json.loads(line)
        m = e.get("message")
        if not m:
            continue
        (md_all if m["role"] == "assistant" else user_all).append(m["content"] if isinstance(m["content"], str) else m["content"][0]["text"])
md = "\n\n".join(md_all)
MATH = re.compile(r"(?<!\\)\$\$[^$]+(?<!\\)\$\$|(?<!\\)\$[^$\n]+(?<!\\)\$")
spans = MATH.findall(md)
plain = MATH.sub(lambda m: " " * len(m.group(0)), md)  # text with math blanked out, for the "missed"/leftover scans
print(f"files={len(glob.glob(folder + '/*.jsonl'))} assistant_turns={len(md_all)} math_spans={len(spans)} display={sum(s.startswith('$$') for s in spans)}")

PROSE = re.compile(r"\b(vs|or|if|of|the|and|for|where|with|e\.g\.)\b")
print("\n=== suspicious spans (English words inside math) ===")
sus = [s for s in spans if PROSE.search(s.strip("$"))]
for s in sus[:25]:
    print("  ", s[:150])
print(f"  total: {len(sus)}")

print("\n=== parenthesis groups that still contain a LaTeX command (missed) ===")
missed = []
for m in re.finditer(r"\(([^()\n]*\\[A-Za-z]+[^()\n]*)\)", plain):
    a, b = m.start(), m.end()
    missed.append(m.group(0))
for s in missed[:25]:
    print("  ", s[:150])
print(f"  total: {len(missed)}")

print("\n=== leftovers outside math: '*{' or ', ,' ===")
left = [l for l in plain.split("\n") if re.search(r"\*\{|, ,", l)]
for l in left[:8]:
    print("  ", l[:160])
print(f"  total lines: {len(left)}")

print("\n=== KaTeX sanity: unbalanced braces / parens inside spans ===")
bad = []
for s in spans:
    inner = s.strip("$")
    if inner.count("{") != inner.count("}") or inner.count("(") != inner.count(")") or inner.count("[") != inner.count("]"):
        bad.append(s)
for s in bad[:15]:
    print("  ", s[:150])
print(f"  total: {len(bad)}")

if n_random:
    random.seed(1)
    print(f"\n=== random sample of {n_random} inline spans (eyeball false positives) ===")
    for s in random.sample([s for s in spans if s.startswith("$") and not s.startswith("$$")], min(n_random, len(spans))):
        print("  ", s[:140])
