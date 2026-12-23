# bookcase-ops LLM backend: llamacpp

Part of the [LLM backends](SETUP-LLM-BACKEND.md).

[llama.cpp](https://github.com/ggml-org/llama.cpp)'s own `llama-server`: a C++ engine that reads GGUF files, with an OpenAI-compatible API, speculative decoding
( including DFlash drafters ), vision through a projector file, and a Prometheus `/metrics`. One model per process here.

* **Both GPUs**, as a layer split ( `--split-mode layer`: consecutive layers on each card, so a token crosses once and NVLink hardly matters ).
* **It starts scaled to 0.** See [Switching between engines](SETUP-LLM-BACKEND.md#switching-between-engines).
* **Official image, pinned by digest.** `ghcr.io/ggml-org/llama.cpp:server-cuda` ( CUDA 12.8 ), build b13597 from 2026-12-22. Nothing to build.
* **Why not `server-cuda13`:** that image is built on CUDA 13.5, and its `NVIDIA_REQUIRE_CUDA` only lets drivers older than 595 start it for datacentre brands ( `tesla`, `quadro` and so on ).
  The 3090s are GeForce cards on driver 580, so the container would be refused. `server-cuda` asks for `cuda>=12.8`, which driver 580 meets.
* **Status: running since 2026-12-23.** Q8_0 and UD-Q4_K_XL have both been measured ( [SETUP-LLM-MTP.md](SETUP-LLM-MTP.md) sections 20 and 21 ): Q4 is about 1.8 times faster than Q8_0 in a pi session ( median 127.5 against 71.4 tok/sec ).
  glimmer-turbo was built and measured the same day: 1.6 to 3.0 times the stock Q4 numbers, on one GPU instead of two ( [section 22](SETUP-LLM-MTP.md) ).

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

## glimmer-turbo

[glimmer-turbo](https://github.com/NevermindNilas/glimmer-turbo) is a patch set on a pinned llama.cpp, for **one** 24GB RTX 3090 ( its README: "tested on the RTX 3090 only" ), which claims 1.7-2.1 times stock llama.cpp. As its README describes it, it repacks Meta's INT4 weights ( every block of 256 shares one scale and offset, which the file
stores eight times ) so they run on the GPU's INT4 tensor cores ( a 16-token pass from 31 to 19 ms ), drafts a *tree* of continuations instead of a chain, and fuses the attention kernels for a `q8_0` KV cache. Its limits, from the same README:

* the fast paths are written for **Meta's INT4 Q4_K target with its DFlash2 drafter and a `q8_0` cache**; "other models and settings run on normal llama.cpp code";
* it needs **one slot** ( `-np 1` ): with two or more it falls back to plain drafts;
* vision is possible, but the projector runs on the CPU ( about 20 s an image ), so the entry leaves it off;
* it installs on a host with `./install.sh`; there is no image, which is what `docker/glimmer-turbo/Dockerfile` is for.

The registry entry is `muse-glimmer-1.5-30b-int4-glimmer-turbo`: **one GPU** ( `gpu_count: 1`, so the other 3090 sits idle ), Meta's `Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf` ( 15.7 GB ) and its `dflash-...-INT4-Q4_K.gguf` drafter ( 1.88 GB ), no projector, one slot, the `q8_0` KV cache,
262144 context, and the three environment variables its `run.sh` sets ( `SPEC_TREE_N`, `SPEC_TREE_GROW`, `LLAMA_ARG_BATCH` ). It isn't the active model, so nothing changes until you `model load` it.

### Checked before building

* **The patches apply.** `glimmer-turbo.patch`, `glimmer-w8-attn.patch` and `glimmer-mask-free-attn.patch`, in that order, apply cleanly to llama.cpp `e922afc6` ( 2026-12-18; the commit in its `versions.env` ), changing 90 files.
* **The flags and logs match the tooling.** That tree has every flag the role passes ( `--fit`, `--spec-type`, `--spec-draft-n-max`, `--model-draft`, `-ngld`, `--metrics`, `--jinja` ), the `draft acceptance = ... mean len = ...` log line, the `stop processing` and `eval time` lines and the `llamacpp:` metrics, so `llm.py speed llamacpp` and `metric llamacpp` should read it unchanged.
* **The model files.** At the HuggingFace revision its installer pins ( `916bf4e6…` ), the content hashes HF lists for the two files equal the `TARGET_SHA` and `DRAFT_SHA` in its `versions.env`, and range requests work, so a half-finished download resumes. Unsloth's `UD-Q4_K_XL` is *not* the same file ( its hash differs ), and I haven't compared the tensors, so the entry uses Meta's.
* **The Dockerfile's source steps.** They ran under `/bin/sh` ( fetch glimmer-turbo at its pinned commit, fetch the llama.cpp commit from its `versions.env`, apply the three patches ). The compile came afterwards, on your machine: about 7 minutes of CUDA with `JOBS=8`. It failed at the final link, because `libcuda.so.1` isn't in a build container, and `-Wl,--allow-shlib-undefined` ( as in llama.cpp's own Dockerfile ) fixed it.

### Build the image ( WSL )

The image is `nvidia/cuda:12.8.1-devel` to compile and `-runtime` to run, the compile is for sm_86 only, and the CPU code is baseline x86-64 ( no AVX2: Proxmox's default VM CPU type has none, and everything that matters is on the GPU ). The pin is one commit of the glimmer-turbo repo; its `versions.env` decides the llama.cpp commit,
because the patches only apply to that one. It is 5-20 minutes of CUDA compiling; use `JOBS=2` below if the WSL machine has under 16GB ( see the `.wslconfig` note in [SETUP-LLM-BE-SONAR.md](SETUP-LLM-BE-SONAR.md#build-the-image) ).

```
cd /mnt/c/Users/knoxg/workspace-2026-06-randomnoun/git/bookcase-ops
docker build --build-arg JOBS=8 -t docker-releases.nexus3.dev.randomnoun/glimmer-turbo:e922afc-37769c2 docker/glimmer-turbo
docker login docker-releases.nexus3.dev.randomnoun
docker push docker-releases.nexus3.dev.randomnoun/glimmer-turbo:e922afc-37769c2
```

As for sonar, nexus3's `docker-releases` takes the push and `docker-combined` is what the node pulls from, so the entry's image is `docker-combined.nexus3.dev.randomnoun/glimmer-turbo:e922afc-37769c2`. If the push fails on the big layer with a timeout, use `docker save` and `skopeo copy` as in the sonar doc. To check the node can pull it, from `bnenod05`:
`sudo ctr -n k8s.io images pull docker-combined.nexus3.dev.randomnoun/glimmer-turbo:e922afc-37769c2`. `docker run --rm --entrypoint cat <image> /app/llama-commit.txt` prints the llama.cpp commit that was built.

### Run it and measure

```
python3 bin/llm.py model load muse-glimmer-1.5-30b-int4-glimmer-turbo     # re-applies the role; the first start downloads 17.6 GB from Meta
sudo sha256sum /mnt/models/pvc-*_dev-llamacpp_llamacpp-pvc/models/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf     # on bnenod05; should be ded20b3bb3e98b9872a53e6e4c59b4b2e4c77d793c9559ac5c534d415addeb91
python3 bin/llm_util.py longprompt
python3 bin/llm_util.py bench --runs 3 --reasoning-effort low --max-tokens 4000 --save /tmp/bench-glimmer-turbo
```

The role's init container doesn't check hashes, so the `sha256sum` is the check ( the drafter's should be `f60ab6dee1087d830cea161e8b9aa0190fe4e1dd857a78caa892aa2664f461d2` ). Then the pi session and `speed llamacpp` / `metric llamacpp` as for the other entries. If the pod stays in `ImagePullBackOff`, the image isn't in nexus3 yet or the node can't pull it; `model load muse-glimmer-1.5-30b-ud-q4_k_xl` puts the stock engine back.

### What to compare it with

The stock UD-Q4_K_XL numbers in [SETUP-LLM-MTP.md](SETUP-LLM-MTP.md) section 21: pi session median 127.5 tok/sec, code bench 274.4. Those are on **two** GPUs; the stock engine on one GPU wasn't measured. A layer split runs one card at a time, so I'd expect one GPU to be about the same speed as two, but that is reasoning, not a measurement.
To separate the tree drafting from the INT4 kernels, remove the three `env:` lines from the entry and re-apply: without `SPEC_TREE_N` it drafts plain chains, which is its `TREE=0`. The first measurements are in [SETUP-LLM-MTP.md](SETUP-LLM-MTP.md) section 22.

### Things I haven't been able to check

* The sha256 of the downloaded files on glimmer-turbo wasn't recorded. Whether the tree drafting or the INT4 kernels account for more of the gain is untested.
* Whether Unsloth's `UD-Q4_K_XL` holds the same tensors as Meta's INT4 file ( their sizes are 320 bytes apart ). The first code reply was byte-identical between them ( [section 22](SETUP-LLM-MTP.md) ), so probably, but no tensor-level comparison was done, and it is untested whether glimmer-turbo's fast path accepts unsloth's file ( it checks every block while loading ). If it does, one 15.7 GB file would serve both engines.
* VRAM use and start times: neither has been recorded here for any entry.
