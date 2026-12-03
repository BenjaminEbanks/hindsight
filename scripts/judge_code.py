"""Blind LLM ratings of each setup's final code (eval/lab/PREREG_redesign_eval.md, "LLM judge").

    python scripts/judge_code.py --code <dir>/<task>/<setup>/ --data <slopcode data> \
        --out <ratings dir> [--judge gpt|opus] [--only task/setup ...] [--passes 2] [--max-usd 15]

--judge opus rates with Claude Opus 5.5 through Ornn's Anthropic-format endpoint
(run with `uv run --with anthropic`); the prompt, code and file order are the same.

The key is read from the ORNN_API_KEY environment variable. Each rating is saved as it
arrives, so a stopped run continues where it left off.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

BASE_URL = "https://api.inference.ornn.com/v1/chat/completions"
MODEL = "openai/gpt-6.1-terra"
PRICE = (1.0, 5.0)  # $ per million input, output tokens (Ornn's list price)
# The second judge: Claude Opus 5.5, through Ornn's Anthropic-format endpoint.
OPUS_BASE_URL = "https://api.inference.ornn.com"
OPUS_MODEL = "anthropic/claude-opus-5.5"
OPUS_PRICE = (4.0, 20.0)
SOURCE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java",
              ".rb", ".c", ".h", ".cpp", ".hpp", ".cs", ".kt", ".sh", ".toml", ".cfg",
              ".ini", ".md"}
SKIP_NAMES = {"uv.lock", "package-lock.json", "poetry.lock", "yarn.lock", "Cargo.lock"}
MAX_FILE = 200_000
MAX_CODE = 600_000
# The setup must not show. These are replaced in every setup alike.
REVEALING = re.compile(r"\bHindsight\b|\bredesign(?:s|ed)?\b", re.I)
# No "tests": only Hindsight's workers wrote test files, so the judge sees source only.
DIMENSIONS = ["overall", "readability", "extensibility", "modularity", "simplicity",
              "robustness"]

PROMPT = """You are a senior engineer reviewing a codebase that another engineer wrote to
meet the specification below. The specification arrived in checkpoints, one after another;
the code is the final version, after the last checkpoint. Judge the code as you would in a
careful code review, as someone who will have to maintain and extend it.

Rate each of these from 1 (very poor) to 10 (excellent). Use the whole scale; 5 is an
ordinary working codebase with noticeable problems.

- overall: overall quality of the code, all things considered.
- readability: names, structure and flow make the code easy to follow.
- extensibility: the likely next requirements (more of the kind seen in the checkpoints)
  would fit without rewriting large parts.
- modularity: clear separation of concerns, cohesive units, sensible boundaries.
- simplicity: no duplication, dead code, or needless complexity for what it does.
- robustness: errors, invalid input and edge cases are handled deliberately.

You are shown the source without its test files; do not judge testing. Do not judge
whether the code passes hidden tests; judge its design and craft.
Answer with only this JSON:
{"overall": n, "readability": n, "extensibility": n, "modularity": n, "simplicity": n,
 "robustness": n, "strengths": "<one sentence>", "weaknesses": "<one sentence>"}

=== SPECIFICATION ===
{spec}

=== CODE ({note}) ===
{code}
"""


def spec_text(task_dir: Path) -> str:
    steps = sorted((task_dir / "steps").glob("round-*"), key=lambda p: int(p.name.split("-")[1]))
    parts = [f"--- Checkpoint {i} ---\n{(s / 'instruction.md').read_text().strip()}"
             for i, s in enumerate(steps, 1)]
    return "\n\n".join(parts)[:60_000]


def code_files(root: Path) -> list[Path]:
    out = []
    for p in sorted(root.rglob("*")):
        if (p.is_file() and p.suffix.lower() in SOURCE_EXT and p.name not in SKIP_NAMES
                and p.stat().st_size <= MAX_FILE):
            out.append(p)
    return out


def is_test(p: Path) -> bool:
    return (any(part in ("tests", "test", "__tests__") for part in p.parts)
            or p.name.startswith("test_")
            or p.name.endswith(("_test.go", ".test.ts", ".test.js", "_test.py")))


def code_text(root: Path, seed: int) -> tuple[str, str]:
    """Source files without tests, in an order set by the seed; cut at MAX_CODE."""
    src = [p for p in code_files(root) if not is_test(p)]
    random.Random(seed).shuffle(src)
    chunks, size, left_out = [], 0, 0
    for p in src:
        body = REVEALING.sub("earlier draft", p.read_text(errors="replace"))
        piece = f"--- {p.relative_to(root)} ---\n{body}\n"
        if size + len(piece) > MAX_CODE:
            left_out += 1
            continue
        chunks.append(piece)
        size += len(piece)
    note = f"{len(chunks)} files" + (f"; {left_out} left out for length" if left_out else "")
    return "".join(chunks), note


class Spend:
    def __init__(self, limit: float, price=PRICE):
        self.limit, self.usd, self.lock, self.price = limit, 0.0, threading.Lock(), price

    def add(self, usage: dict) -> None:
        with self.lock:
            self.usd += (usage.get("prompt_tokens", usage.get("input_tokens", 0)) * self.price[0]
                         + usage.get("completion_tokens", usage.get("output_tokens", 0))
                         * self.price[1]) / 1e6

    def over(self) -> bool:
        return self.usd >= self.limit


def call(prompt: str, key: str) -> dict:
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": prompt}],
                       "max_completion_tokens": 32000, "reasoning_effort": "high"}).encode()
    for attempt in range(5):
        req = urllib.request.Request(BASE_URL, data=body, headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(20 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:300]!r}") from None
        except (urllib.error.URLError, TimeoutError):
            if attempt < 4:
                time.sleep(20 * (attempt + 1))
                continue
            raise
    raise RuntimeError("no response")


_opus = None


def call_opus(prompt: str, key: str) -> dict:
    """Same request to Claude Opus 5.5; returns the reply in the shape call() returns.
    Thinking is always on for this model; effort "high" matches the GPT judge's."""
    global _opus
    import anthropic
    if _opus is None:
        _opus = anthropic.Anthropic(base_url=OPUS_BASE_URL, api_key=key, max_retries=5,
                                    timeout=900.0)
    with _opus.messages.stream(model=OPUS_MODEL, max_tokens=32000,
                               output_config={"effort": "high"},
                               messages=[{"role": "user", "content": prompt}]) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError(f"refused: {msg.stop_details}")
    text = "".join(b.text for b in msg.content if b.type == "text")
    return {"choices": [{"message": {"content": text}}],
            "usage": {"input_tokens": msg.usage.input_tokens,
                      "output_tokens": msg.usage.output_tokens,
                      "stop_reason": msg.stop_reason}}


def parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    obj = json.loads(m.group(0)) if m else {}
    for d in DIMENSIONS:
        v = obj.get(d)
        if not isinstance(v, (int, float)) or not 1 <= v <= 10:
            raise ValueError(f"bad or missing {d}: {v!r}")
    return obj


def rate(item: tuple[str, str, int], args, key: str, spend: Spend) -> str:
    task, setup, n = item
    dest = args.out / f"{task}--{setup}--{n}.json"
    if dest.exists():
        return f"{dest.name}: already rated"
    if spend.over():
        return f"{dest.name}: skipped, spend limit reached"
    code, note = code_text(args.code / task / setup, seed=n * 7919 + zlib.crc32(task.encode()) % 1000)
    prompt = PROMPT.replace("{spec}", spec_text(args.data / task)).replace(
        "{note}", note).replace("{code}", code)
    t0 = time.time()
    resp = (call_opus if args.judge == "opus" else call)(prompt, key)
    usage = resp.get("usage") or {}
    spend.add(usage)
    text = resp["choices"][0]["message"].get("content") or ""
    try:
        ratings, error = parse(text), ""
    except (ValueError, json.JSONDecodeError) as e:
        ratings, error = {}, str(e)
    out = {"task": task, "setup": setup, "pass": n, "judge": args.judge,
           "ratings": ratings, "error": error,
           "note": note, "usage": usage, "seconds": round(time.time() - t0, 1),
           "raw": text[:4000]}
    if error:
        (args.out / "failed").mkdir(exist_ok=True)
        (args.out / "failed" / dest.name).write_text(json.dumps(out, indent=1))
        return f"{dest.name}: unparseable ({error})"
    dest.write_text(json.dumps(out, indent=1))
    return f"{dest.name}: overall {ratings['overall']} (${spend.usd:.2f} so far)"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", type=Path, required=True)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", nargs="*", help="task/setup pairs")
    ap.add_argument("--passes", type=int, default=2)
    ap.add_argument("--parallel", type=int, default=6)
    ap.add_argument("--max-usd", type=float, default=15.0)
    ap.add_argument("--judge", choices=("gpt", "opus"), default="gpt")
    args = ap.parse_args()
    key = os.environ.get("ORNN_API_KEY", "")
    if not key:
        raise SystemExit("set ORNN_API_KEY")
    args.out.mkdir(parents=True, exist_ok=True)
    pairs = ([tuple(x.split("/")) for x in args.only] if args.only else
             [(t.name, s.name) for t in sorted(args.code.iterdir()) for s in sorted(t.iterdir())])
    items = [(t, s, n) for n in range(1, args.passes + 1) for t, s in pairs]
    spend = Spend(args.max_usd, OPUS_PRICE if args.judge == "opus" else PRICE)
    with cf.ThreadPoolExecutor(args.parallel) as pool:
        futures = {pool.submit(rate, it, args, key, spend): it for it in items}
        for f in cf.as_completed(futures):
            try:
                print(f.result(), flush=True)
            except Exception as e:  # noqa: BLE001 - report and carry on
                print(f"{futures[f]}: failed: {str(e)[:300]}", flush=True)
    print(f"spent about ${spend.usd:.2f} at list price", flush=True)


if __name__ == "__main__":
    main()
