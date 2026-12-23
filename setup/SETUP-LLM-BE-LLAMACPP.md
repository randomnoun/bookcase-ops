# bookcase-ops LLM backend: llamacpp

Part of the [LLM backends](SETUP-LLM-BACKEND.md).

[llama.cpp](https://github.com/ggml-org/llama.cpp)'s own `llama-server`: a C++ engine that reads GGUF files, with an OpenAI-compatible API, speculative decoding
( including DFlash drafters ), vision through a projector file, and a Prometheus `/metrics`. One model per process here.

* **Both GPUs**, as a layer split ( `--split-mode layer`: consecutive layers on each card, so a token crosses once and NVLink hardly matters ).
* **It starts scaled to 0.** See [Switching between engines](SETUP-LLM-BACKEND.md#switching-between-engines).
* **Official image, pinned by digest.** `ghcr.io/ggml-org/llama.cpp:server-cuda` ( CUDA 12.8 ), build b13597 from 2026-12-22. Nothing to build.
* **Why not `server-cuda13`:** that image is built on CUDA 13.5, and its `NVIDIA_REQUIRE_CUDA` only lets drivers older than 595 start it for datacentre brands ( `tesla`, `quadro` and so on ).
  The 3090s are GeForce cards on driver 580, so the container would be refused. `server-cuda` asks for `cuda>=12.8`, which driver 580 meets.
* **Status: written 2026-12-23, not yet run on the cluster.** What it does and how fast it is hasn't been seen here; the notes below are from llama.cpp's own docs and the Muse Glimmer recipes.

## Install it

    cd ansible
    . vault-login.sh
    ansible-playbook -e deployments=bnekub03 -e app=llamacpp k8s_llm_bnekub03.yml
    python3 ../bin/llm.py engine set llamacpp --timeout 60m
    python3 ../bin/llm.py model sync

The role is `ansible/roles/llamacpp`, the settings are `ansible/vars/llamacpp/bnekub03.vars.yml` and the model registry is
`ansible/vars/llamacpp/bnekub03-models.vars.yml`, which `llm.py model load NAME` edits like the other engines' registries.
Registry entries take: `model`, `mmproj`, `draft_model` ( file names ), `downloads`, `context_length`, `parallel`, `gpu_count`, `image`, `env`, `extra_args` and the `litellm:` block.

The HuggingFace token is the one already in vault for vllm ( `secret/k8s/bnekub03/secret/dev-vllm/vllm`, field `hf_token` ), so there is nothing more to create.

An init container ( `fetch`, using the image's own `curl` ) downloads the files named in the entry's `downloads` into the PVC at `/root/.cache/models`. A file that is already there is skipped, and a half-finished
download resumes. Follow the first start with:

    kubectl -n dev-llamacpp logs -f deploy/llamacpp -c fetch       # the downloads
    kubectl -n dev-llamacpp logs -f deploy/llamacpp -c llamacpp    # loading; ready when it says the server is listening

`llm.py metric llamacpp` reads `/metrics` ( the server runs with `--metrics` ): token counts, speeds, draft acceptance by position, and with `--sample 30` the rate over a window while you run a long request.
llama-server also has its own average-speed gauges, which the command prints beside the figures it works out itself.

`llm.py speed llamacpp --since 3h --min-out 100` gives one row per request from the pod's log ( like the other engines' `speed` verbs ): prompt size, the share cached, prefill speed of the uncached part,
tokens out, draft acceptance, tokens per forward pass and decode tok/sec, then the median decode speed by prompt-size band. The server's log has no clock times, only minutes since it started, so rows show pod uptime.
The prompt size and cached share are worked out from the context size at the end of each request, because the server logs only how many prompt tokens it processed.
Take a copy of the log ( `kubectl -n dev-llamacpp logs deploy/llamacpp -c llamacpp > file`, then `--file file` ) after a long session: kubernetes rotates container logs.

## Muse Glimmer 1.5 30B: Q8_0 against UD-Q4_K_XL

Meta's [Muse Glimmer 1.5 30B](https://huggingface.co/unsloth/Muse-Glimmer-1.5-30B-GGUF) is a dense 30B model ( 52 layers: 13 with global attention, 39 sliding-window of 2048; 2 KV heads ), text, image and video in, text out, with a
native context of 1M tokens. The registry has two entries from unsloth's GGUFs, built to be compared: the same DFlash drafter ( the 1.88GB `Q4_K_M` one ), the same Q8_0 vision projector, a `q8_0` KV cache,
one slot, 262144 context and Meta's sampling ( temperature 1.0, top-p 0.95, top-k 64 ). Only the target file differs.

| Entry | Target | Size | Notes |
|---|---|---|---|
| `muse-glimmer-1.5-30b-q8_0` ( active ) | `Muse-Glimmer-1.5-30B-Q8_0.gguf` | 29.6 GB | about 32 GiB of the 45.8 GiB across both cards with the drafter and projector, leaving about 13 GiB for the KV cache and buffers |
| `muse-glimmer-1.5-30b-ud-q4_k_xl` | `Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf` | 15.7 GB | fits one card; run across two so the quant is the only change. Try `gpu_count: 1` after |

To compare them:

    python3 bin/llm.py model load muse-glimmer-1.5-30b-q8_0        # restarts the pod; the first start downloads ~34 GB
    python3 bin/llm_util.py bench --runs 3 --reasoning-effort low
    python3 bin/llm.py model load muse-glimmer-1.5-30b-ud-q4_k_xl  # downloads ~18 GB more the first time
    python3 bin/llm_util.py bench --runs 3 --reasoning-effort low

`llm_util.py bench` sends the same two fixed prompts ( a code one and a prose one ) to whichever engine is scaled up, through llm.py's port-forward, and times the replies from the client:
time to the first text, and decode tokens per second from the engine's own token count. It reads nothing from the engine's logs, so the figures mean the same for every engine
( ollama has no metrics, and a glimmer-turbo build would be measured the same way ). For llamacpp and vllm it adds the draft acceptance over the run from `/metrics`.
It samples greedily by default ( `--temperature 0` ), so runs repeat; sampling at 1.0 lowers draft acceptance.
Muse Glimmer always reasons, and `--max-tokens` limits reasoning and answer together: a run that spends it all reasoning returns no answer ( the table marks it `NO ANSWER`, with the reasoning tokens
and the answer length in their own columns ), and it can run fast for the wrong reason, because the model copies its own text and a drafter finds that easy. Use `--max-tokens 4000` or more, compare runs that
ended on `stop`, and add `--save DIR` to write each reply ( reasoning and answer ) to a file to read or diff between engines.
For ollama, pass its model name: `bench --engine ollama --model hf.co/unsloth/Muse-Glimmer-1.5-30B-GGUF:Q8_0`.

Both a code and a prose prompt matter: draft acceptance, and so speed, depends heavily on the text ( on the recipe's own box it ranged from 88 tok/sec on prose to 215-260 on code and tool calls ).
Those figures are the recipe author's, with Meta's INT4 file, not measured here. `bench` stays short on purpose: it measures decode speed, not long-context reading ( `llm_util.py longprompt` does that ).

What to expect, as reasoning and not as measurements: decoding reads all the weights once per verified block, one card after the other under a layer split, so unassisted speed is capped by the bytes read. Q8_0 reads about twice
as many as the 4-bit file, so roughly half the speed, before the drafter's help. The drafter was released for Meta's own INT4 weights; how well it is accepted by a Q8_0 target is untested anywhere I found.

### Differences from the tonyd2wild recipe

This is based on [tonyd2wild's 2×3090 recipe](https://github.com/tonyd2wild/Muse-Glimmer-1.5-30B-2x-RTX3090), with these changes:

* The recipe stores the global layers' KV cache as `q4_1` and the sliding-window layers as `f16`, using `--cache-type-k-swa` from llama.cpp [PR #35154](https://github.com/ggml-org/llama.cpp/pull/35154).
  That PR was still open on 2026-12-23 and isn't in the image ( `--cache-type-k-swa` is not in the server README on master ). Here `-ctk q8_0 -ctv q8_0` apply to every layer; the sliding-window layers are small.
* One slot ( `-np 1` ), not 8 sharing a 1M-token pool. That also leaves room to try glimmer-turbo, which only uses its fast path with one slot.
* The recipe pins llama.cpp `a4e65a86`; the image is 107 commits later, with the vision PR ( [#35153](https://github.com/ggml-org/llama.cpp/pull/35153), merged 2026-12-18 ) included.
  The flag names were checked against the image's server README ( `--spec-type draft-dflash`, `--spec-draft-n-max`, `--model-draft`, `--image-max-tokens`, `-ngld`, `--fit` all exist ), but the server hasn't been run.
  If one is wrong, `kubectl -n dev-llamacpp logs deploy/llamacpp -c llamacpp` will say which.
* `--fit off`: so what is in the registry is what runs, and a model that doesn't fit fails with a message and not a quietly shorter context.

### Things that will affect clients ( from the recipe's notes, not seen here )

* Muse Glimmer **always reasons**. `reasoning_effort` ( `low`, `medium`, `high`, `xhigh`; default `xhigh` ) sets how much and nothing turns it off, so a request needs a large `max_tokens` or `content` comes back empty.
  The `pi_max_tokens_rules` have a 32768 rule for this engine. To lower the server-wide default, add `--chat-template-kwargs '{"reasoning_effort":"high"}'` to the entry's `extra_args`.
* `tool_choice: "none"` returned HTTP 500 at the recipe's pinned commit when the model wanted a tool. `reasoning_effort` is case-sensitive.

## If the second one looks good: glimmer-turbo

[glimmer-turbo](https://github.com/NevermindNilas/glimmer-turbo) is a patch set on a pinned llama.cpp, for **one** 24GB 3090, claiming 1.7-2.1× stock llama.cpp. From its README and scripts ( read 2026-12-23 ):

* Its fast paths are written for **Meta's INT4 Q4_K target with its DFlash2 drafter and a q8_0 KV cache**; "other models and settings run on normal llama.cpp code". A Q8_0 target gets none of it.
* It needs `-np 1`: with two or more slots it falls back to plain drafts.
* Nothing in its README, `run.sh` or `install.sh` mentions splitting across two cards. Its measured VRAM is 17-19.5 GB at 262144 context.
* It installs on a Linux host with `./install.sh`; there is no image. Using it here means building one ( llama.cpp at its pinned commit, its patches, CUDA, sm_86 ) and pushing it to nexus3, as for [sonar](SETUP-LLM-BE-SONAR.md#build-the-image).
* Whether unsloth's `UD-Q4_K_XL` takes its fast path is open: it is within 320 bytes of Meta's INT4 file, so it may hold the same tensors, but that hasn't been compared tensor by tensor. Meta's file is
  [`meta-models/Muse-Glimmer-1.5-30B-GGUF`](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF), `Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf`.

So the plain llama.cpp numbers for `UD-Q4_K_XL` on `gpu_count: 1` are the baseline to beat.

### Things I haven't been able to check

* That `server-cuda` starts on the node, and that its default CUDA architectures include sm_86 as the CMake file says ( the 3090s ).
* That `draft-dflash` accepts the Q4_K_M drafter against these targets.
* That `-ctk q8_0 -ctv q8_0` works with the sliding-window layers on this build.
* Speeds, start times and VRAM use: none have been measured here.
