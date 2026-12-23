#!/usr/bin/env python3
"""Tests to run against an engine that is already serving ( the speed and metric verbs in llm.py only read what it logged ).

    python3 llm_util.py longprompt                 # one request at each of 8k, 190k and 250k tokens, to the engine that is scaled up
    python3 llm_util.py longprompt --tokens 120000 --engine strata
    python3 llm_util.py bench --runs 3 --reasoning-effort low     # the same prompts through any engine, timed by the client

Needs what llm.py needs: kubectl, and `. vault-login.sh` for the engines that have an API key. It reaches the engine through llm.py's temporary
kubectl port-forward, so it doesn't go through litellm and nothing it sends is logged in langfuse.
"""

import json
import statistics
import sys
import time
from pathlib import Path

import click
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402

WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo sierra tango".split()
PASSPHRASE = "marmalade-4471"


def filler(lines):
    """Repetitive numbered lines. The same text is produced for the same count, so a longer prompt starts with a shorter one's text and Strata's conversation cache can reuse it."""
    return "\n".join(f"Entry {i:05d}: " + " ".join(WORDS[(i + j) % len(WORDS)] for j in range(12)) + "." for i in range(lines))


def build_prompt(lines):
    return (f"The passphrase for this test is {PASSPHRASE}. Remember it.\n\n" + filler(lines) +
            "\n\nIgnore the entries above. What was the passphrase given at the very start? Reply with the passphrase only.")


def headers_for(engine):
    if engine == "strata":
        return llm.strata_headers()
    if engine == "ninfer":
        return llm.ninfer_headers()
    if engine == "tabbyapi":
        return llm.tabbyapi_headers()
    return {}


def restart_count(engine):
    pods = json.loads(llm.kubectl("-n", llm.ENGINES[engine]["ns"], "get", "pods", "-o", "json"))["items"]
    return sum(s["restartCount"] for p in pods for s in p["status"].get("containerStatuses", []))


def ask(session, base, headers, model, lines, max_tokens, budget, timeout):
    """One chat request. Returns a dict of what came back, or {'error': ...}."""
    body = {"model": model, "max_tokens": max_tokens, "temperature": 0, "messages": [{"role": "user", "content": build_prompt(lines)}]}
    if budget is not None:
        body["reasoning_budget_tokens"] = budget
    t = time.time()
    try:
        r = session.post(f"{base}/v1/chat/completions", headers=headers, json=body, timeout=timeout)
    except requests.RequestException as e:
        return {"error": f"{type(e).__name__}: {str(e)[:200]}", "seconds": time.time() - t}
    seconds = time.time() - t
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}: {r.text[:300]}", "seconds": seconds}
    j = r.json()
    msg = j["choices"][0]["message"]
    usage = j.get("usage") or {}
    return {"seconds": seconds, "prompt": usage.get("prompt_tokens"), "out": usage.get("completion_tokens"),
            "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0, "finish": j["choices"][0].get("finish_reason"),
            "content": msg.get("content") or ""}


@click.group()
@click.option("--cluster", default=llm.CLUSTER, show_default=True, envvar="LLM_CLUSTER")
def cli(cluster):
    """Tests to run against a serving engine."""
    llm.CLUSTER = cluster


@cli.command("longprompt")
@click.option("--engine", type=click.Choice(list(llm.ENGINES)), help="Default: the engine that is currently scaled up.")
@click.option("--tokens", "sizes", multiple=True, type=int, help="Prompt size to aim for, in tokens; repeat for several. Default: 8000, 190000 and 250000.")
@click.option("--max-tokens", default=300, show_default=True, help="Reply limit. The answer is only the passphrase, so a small number does.")
@click.option("--reasoning-budget", type=int, default=None, help="reasoning_budget_tokens to send ( strata only; default 100 there, so the answer isn't spent on thinking ).")
@click.option("--model", help="Model name to send. Default: what the engine reports at /v1/models.")
@click.option("--timeout", default=1500, show_default=True, help="Seconds to wait for each reply.")
def longprompt(engine, sizes, max_tokens, reasoning_budget, model, timeout):
    """Send prompts of increasing size with a passphrase on the first line, and check the engine answers with it.

    It first sends a small prompt to find how many tokens a line of filler is for this model's tokenizer, then one request per
    size in order ( smallest first; each longer prompt starts with the shorter one's text, so a caching engine reuses it ).
    Per request it prints the prompt tokens the engine counted, how many came from its cache, the time, the reading speed of the
    uncached part, the reply speed, and whether the passphrase came back. It also says whether the pod restarted meanwhile: an
    out-of-memory restart during a long prompt is what this is for. Filler text and a one-word answer show that the cache and the
    attention fit, not that the model reads long documents well.
    """
    engine = llm.current_engine(engine)
    sizes = sorted(sizes) or [8000, 190000, 250000]
    if engine == "strata" and reasoning_budget is None:
        reasoning_budget = 100
    if reasoning_budget is not None and engine != "strata":
        click.echo(f"( reasoning_budget_tokens is only known to strata; sending it to {engine} anyway )", err=True)
    headers = headers_for(engine)
    before = restart_count(engine)
    with llm.forward(engine) as base:
        session = requests.Session()
        session.trust_env = False
        if model is None:
            try:
                model = llm.serving(engine)[0]
            except (click.ClickException, IndexError):
                model = "default"
        click.echo(f"{engine}: model {model}, restarts so far {before}, reply limit {max_tokens}"
                   + (f", reasoning budget {reasoning_budget}" if reasoning_budget is not None else ""))
        probe = ask(session, base, headers, model, 300, max_tokens, reasoning_budget, timeout)
        if "error" in probe or not probe.get("prompt"):
            raise click.ClickException(f"the calibration request failed: {probe.get('error', 'no usage in the reply')}")
        per_line = (probe["prompt"] - 60) / 300
        click.echo(f"calibration: 300 lines = {probe['prompt']:,} tokens ( about {per_line:.1f} per line )\n")
        rows, failed = [], False
        for target in sizes:
            lines = max(1, int((target - 60) / per_line))
            r = ask(session, base, headers, model, lines, max_tokens, reasoning_budget, timeout)
            if "error" in r:
                rows.append([f"{target:,}", "-", "-", f"{r['seconds']:.0f}", "-", "-", r["error"][:90]])
                failed = True
                continue
            fresh = max(r["prompt"] - r["cached"], 0)
            read = f"{fresh / r['seconds']:,.0f}" if fresh and r["seconds"] else "-"
            ok = PASSPHRASE in r["content"]
            rows.append([f"{target:,}", f"{r['prompt']:,}", f"{100 * r['cached'] / r['prompt']:.0f}%" if r["prompt"] else "-", f"{r['seconds']:.1f}",
                         read, str(r["out"]), "passphrase recalled" if ok else f"NOT recalled ( finish {r['finish']}: {r['content'][:60]!r} )"])
            failed = failed or not ok
    after = restart_count(engine)
    llm.show_table(["aimed", "prompt tokens", "cached", "seconds", "uncached tok/s ( incl. reply )", "out", "result"], rows, left=(6,))
    click.echo(f"\nrestarts: {before} before, {after} after" + ("  <- the pod restarted during the test" if after != before else ""))
    click.echo("see also: python3 llm.py speed " + engine + " --last " + str(len(sizes) + 1) + "   ( the engine's own read and decode speeds for these requests )")
    if failed or after != before:
        raise click.exceptions.Exit(1)


# --- bench ------------------------------------------------------------------------------------------------------------

# Fixed prompts, so every engine is asked the same thing. Draft acceptance, and so speed, depends a lot on the text: code is the easy case for
# a drafter and prose the hard one, so both are here.
BENCH_PROMPTS = {
    "code": "Write a Python class LRUCache with get and put that run in O(1), using an OrderedDict, with type hints and docstrings, "
            "and then a pytest file with six tests that cover eviction order, updating an existing key, and a capacity of one. Reply with code only.",
    "prose": "In about 350 words, explain to a curious teenager how a bicycle stays upright when it is moving, and why it falls over when it stops. "
             "Do not use bullet points or headings.",
}

# the /metrics prefix of the engines whose speculative-decoding counters bench can read
SPEC_PREFIX = {"llamacpp": "llamacpp:", "vllm": "vllm:"}


def spec_counters(engine):
    """( drafts, draft tokens, accepted tokens ) from the engine's /metrics, or None if it has none or can't be read."""
    prefix = SPEC_PREFIX.get(engine)
    if not prefix:
        return None
    try:
        v, _ = llm.parse_prefixed(llm.engine_api(engine, "GET", "/metrics"), prefix)
    except click.ClickException:
        return None
    return tuple(v.get(n, 0) for n in ("spec_decode_num_drafts_total", "spec_decode_num_draft_tokens_total", "spec_decode_num_accepted_tokens_total"))


def stream_chat(session, base, headers, model, prompt, max_tokens, temperature, effort, timeout):
    """One streamed chat request, timed from the client. Returns a dict, or {'error': ...}.

    ttft is the time to the first piece of text of any kind ( reasoning or answer ), decode is ( output tokens - 1 ) over the time from the first
    piece to the last, using the engine's own count of output tokens from the final usage chunk ( chunks are not tokens: a speculative engine
    sends several tokens at once ). Reasoning models count their reasoning in the output tokens, so this is the speed of everything generated."""
    body = {"model": model, "stream": True, "stream_options": {"include_usage": True}, "max_tokens": max_tokens,
            "temperature": temperature, "messages": [{"role": "user", "content": prompt}]}
    if effort:
        body["reasoning_effort"] = effort
    t0 = time.time()
    first = last = usage = finish = None
    reasoning, answer = [], []
    try:
        with session.post(f"{base}/v1/chat/completions", headers=headers, json=body, stream=True, timeout=timeout) as r:
            if r.status_code != 200:
                return {"error": f"HTTP {r.status_code}: {r.text[:300]}", "seconds": time.time() - t0}
            for raw in r.iter_lines(chunk_size=1, decode_unicode=True):  # not the default 512 bytes: that holds events back and inflates ttft
                if not raw or not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if data == "[DONE]":
                    break
                j = json.loads(data)
                usage = j.get("usage") or usage
                for ch in j.get("choices") or []:
                    d = ch.get("delta") or {}
                    thought = d.get("reasoning_content") or d.get("reasoning")
                    if d.get("content") or thought:
                        last = time.time()
                        first = first or last
                    if thought:
                        reasoning.append(thought)
                    if d.get("content"):
                        answer.append(d["content"])
                    finish = ch.get("finish_reason") or finish
    except (requests.RequestException, ValueError) as e:
        return {"error": f"{type(e).__name__}: {str(e)[:200]}", "seconds": time.time() - t0}
    end = time.time()
    if first is None:
        return {"error": "the reply had no text", "seconds": end - t0}
    out = (usage or {}).get("completion_tokens")
    reasoning, answer = "".join(reasoning), "".join(answer)
    # reasoning tokens: the engine's own count if it gives one, else split the output tokens by characters ( an estimate: reasoning and answer
    # text don't have the same characters per token )
    exact = ((usage or {}).get("completion_tokens_details") or {}).get("reasoning_tokens")
    if exact is not None:
        reasoning_tokens, estimated = exact, False
    elif out and (reasoning or answer):
        reasoning_tokens, estimated = round(out * len(reasoning) / (len(reasoning) + len(answer))), True
    else:
        reasoning_tokens, estimated = None, False
    return {"seconds": end - t0, "ttft": first - t0, "prompt": (usage or {}).get("prompt_tokens"), "out": out, "finish": finish,
            "decode": (out - 1) / (last - first) if out and out > 1 and last > first else None,
            "reasoning": reasoning, "answer": answer, "reasoning_tokens": reasoning_tokens, "reasoning_estimated": estimated}


@cli.command("bench")
@click.option("--engine", type=click.Choice(list(llm.ENGINES)), help="Default: the engine that is currently scaled up.")
@click.option("--model", help="Model name to send. Default: what the engine reports ( ollama must be told: pass its model name, e.g. hf.co/unsloth/...:Q8_0 ).")
@click.option("--prompt", "kinds", multiple=True, type=click.Choice(list(BENCH_PROMPTS)), help="Which prompts; repeat for several. Default: all.")
@click.option("--runs", default=3, show_default=True, help="Requests per prompt, after one warm-up.")
@click.option("--max-tokens", default=1500, show_default=True, help="Reply limit. A reply cut off by it is marked 'length' and still counts for speed.")
@click.option("--temperature", default=0.0, show_default=True, help="0 is greedy, so runs repeat and the engines see the same text. Sampling at 1.0 lowers draft acceptance.")
@click.option("--reasoning-effort", help="reasoning_effort to send ( Muse Glimmer: low, medium, high, xhigh ). Not sent unless given: a model that reasons at its default effort can use the whole reply limit on it.")
@click.option("--no-warmup", is_flag=True, help="Skip the warm-up request ( it loads the model and warms the kernels, so the first timed run isn't slow ).")
@click.option("--timeout", default=600, show_default=True, help="Seconds to wait for each reply.")
@click.option("--save", "save_dir", type=click.Path(file_okay=False), help="Write each reply ( the reasoning and the answer ) to a file under DIR/<engine>-<time>/, to read or diff between runs and engines.")
def bench(engine, model, kinds, runs, max_tokens, temperature, reasoning_effort, no_warmup, timeout, save_dir):
    """Send the same prompts to an engine and time the replies from the client: the same measurement for every engine.

    Unlike the speed and metric verbs it reads nothing from the engine's logs, so it works for ollama ( which has no metrics ) and for any engine
    you add later, and the numbers compare across them. Per request it prints the prompt and output tokens the engine counted, the time to the first text, and
    the decode speed; then the median per prompt. For llamacpp and vllm it also reports the draft acceptance over the whole run, from their /metrics
    ( other engines don't report it ). It reaches the engine through llm.py's kubectl port-forward, not litellm, so nothing is logged in langfuse.

    A model that always reasons can spend the whole reply limit on its reasoning and never write an answer: the table has the reasoning tokens ( an estimate,
    marked ~, unless the engine counts them ) and the length of the answer, and a run with no answer is marked NO ANSWER. Raise --max-tokens until none are.
    Speeds are also given for the runs that finished on their own, since a run cut off mid-reasoning may be copying its own text, which a drafter finds easy.

    The prompts are short, so this measures decode speed, not long-context reading ( for that see `longprompt` ). A prompt that is the same each run
    may be answered from an engine's prompt cache: that affects the prompt side, not the decode speed this is for.
    """
    engine = llm.current_engine(engine)
    kinds = list(kinds) or list(BENCH_PROMPTS)
    headers = headers_for(engine)
    with llm.forward(engine) as base:
        session = requests.Session()
        session.trust_env = False
        if model is None:
            try:
                model = llm.serving(engine)[0]
            except (click.ClickException, IndexError):
                model = None
            if not model:
                raise click.ClickException(f"{engine} reports no model: pass --model")
        click.echo(f"{engine}: model {model}, {runs} run(s) each of {', '.join(kinds)}, temperature {temperature}, reply limit {max_tokens}"
                   + (f", reasoning_effort {reasoning_effort}" if reasoning_effort else ""))
        if not no_warmup:
            w = stream_chat(session, base, headers, model, "Say hello.", 16, temperature, reasoning_effort, timeout)
            if "error" in w:
                raise click.ClickException(f"the warm-up request failed: {w['error']}")
        out_dir = None
        if save_dir:
            out_dir = Path(save_dir) / f"{engine}-{time.strftime('%Y%m%d-%H%M%S')}"
            out_dir.mkdir(parents=True, exist_ok=True)
            click.echo(f"saving replies to {out_dir}")
        before = spec_counters(engine)
        rows, speeds, finished, unanswered, failed = [], {k: [] for k in kinds}, {k: [] for k in kinds}, 0, False
        for kind in kinds:
            for n in range(1, runs + 1):
                r = stream_chat(session, base, headers, model, BENCH_PROMPTS[kind], max_tokens, temperature, reasoning_effort, timeout)
                if "error" in r:
                    rows.append([kind, n, "-", "-", "-", "-", "-", "-", f"{r['seconds']:.1f}", r["error"][:80]])
                    failed = True
                    continue
                if r["decode"]:
                    speeds[kind].append(r["decode"])
                    if r["finish"] == "stop":
                        finished[kind].append(r["decode"])
                no_answer = not r["answer"].strip()
                unanswered += no_answer
                rt = r["reasoning_tokens"]
                rows.append([kind, n, f"{r['prompt']:,}" if r["prompt"] else "-", f"{r['out']:,}" if r["out"] else "?",
                             "-" if rt is None else ("~" if r["reasoning_estimated"] else "") + f"{rt:,}", f"{len(r['answer']):,}", f"{r['ttft']:.2f}",
                             f"{r['decode']:.1f}" if r["decode"] else "-", f"{r['seconds']:.1f}", (r["finish"] or "-") + ("  NO ANSWER" if no_answer else "")])
                if out_dir:
                    (out_dir / f"{kind}-{n}.md").write_text(
                        f"engine {engine}  model {model}  temperature {temperature}  max_tokens {max_tokens}  reasoning_effort {reasoning_effort}\n"
                        f"finish {r['finish']}  out tokens {r['out']}  decode {r['decode'] and round(r['decode'], 1)} tok/s\n\n"
                        f"## prompt\n\n{BENCH_PROMPTS[kind]}\n\n## reasoning\n\n{r['reasoning'] or '(none)'}\n\n## answer\n\n{r['answer'] or '(none)'}\n", encoding="utf-8")
        after = spec_counters(engine)
    llm.show_table(["prompt", "run", "prompt tok", "out tok", "reasoning tok", "answer chars", "first text s", "decode tok/s", "total s", "finish"], rows, left=(0, 9))
    click.echo()
    for kind in kinds:
        if speeds[kind]:
            line = (f"{kind}: median decode {statistics.median(speeds[kind]):.1f} tok/s over {len(speeds[kind])} run(s)"
                    f"  ( range {min(speeds[kind]):.1f}-{max(speeds[kind]):.1f} )")
            if finished[kind] and len(finished[kind]) != len(speeds[kind]):
                line += f";  runs that finished on their own: {statistics.median(finished[kind]):.1f} tok/s over {len(finished[kind])}"
            elif not finished[kind]:
                line += ";  none finished on their own"
            click.echo(line)
        else:
            click.echo(f"{kind}: no speed ( every run failed, or the engine sent no token count )")
    if unanswered:
        click.echo(f"\n{unanswered} run(s) produced no answer: the reply limit ran out during the model's reasoning. Raise --max-tokens ( now {max_tokens} ), or lower the reasoning effort.")
    if before is not None and after is not None:
        drafts, drafted, accepted = (a - b for a, b in zip(after, before))
        if drafts and drafted:
            click.echo(f"draft acceptance over the run: {accepted / drafted:.1%} of draft tokens, {1 + accepted / drafts:.2f} tokens per forward pass")
        else:
            click.echo("draft acceptance: the engine reported no speculative decoding during the run ( is a drafter configured? )")
    elif engine in SPEC_PREFIX:
        click.echo("draft acceptance: could not read /metrics")
    else:
        click.echo(f"draft acceptance: {engine} doesn't report it")
    if failed:
        raise click.exceptions.Exit(1)


if __name__ == "__main__":
    cli()
