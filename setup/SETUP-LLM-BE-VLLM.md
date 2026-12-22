# bookcase-ops LLM backend: vllm

Part of the [LLM backends](SETUP-LLM-BACKEND.md).

[vLLM](https://github.com/vllm-project/vllm) is a Python serving engine with continuous batching, a paged KV cache, speculative decoding and
tool-call and reasoning parsers. It serves OpenAI-compatible APIs, one model per process here.

* **Both GPUs**, with tensor parallelism ( `--tensor-parallel-size 2` ).
* **It starts scaled to 0.** See [Switching between engines](SETUP-LLM-BACKEND.md#switching-between-engines).
* **Official image.** `vllm/vllm-openai` from Docker Hub. Nothing to build. Each registry entry can pin its own image.
* **Patches.** A registry entry can apply patches to the vllm inside the image, see below.
* **Status: running on the cluster since 2026-12-22.** The Qwen4 entry started with `"method":"dflash"` ( which needs the patch ), serves requests, and drafts 7 tokens a step. The NVLink bridge is in use ( `nvidia-smi topo -m` shows `NV4`, and vLLM logs `Using ['CUSTOM', 'PYNCCL']` for the tensor-parallel group ). Over its first 11 requests ( 105,257 prompt and 12,839 generated tokens, 75.5% of prompt tokens served from the prefix cache ), `llm.py metric vllm` reported:
    * 4.7 ms mean time per output token, about **212 tok/sec per request** after the first token;
    * 0.365 s mean time to first token, and 5.0 s mean request latency;
    * speculation: 3.09 tokens per forward pass, 29.9% of draft tokens accepted, falling from 66.9% at draft position 1 to 10.3% at position 7.

    That is an average over a handful of mixed requests, not a controlled test, and it isn't comparable with the recipe's 350-430 tok/sec, which is single-stream greedy code on the W8-Dense checkpoint. A like-for-like run would use `metric vllm --sample 30` during one long code generation.
* **Needs a HuggingFace token in vault**, at `secret/k8s/bnekub03/secret/dev-vllm/vllm`, field `hf_token`: the vars file reads it, so the playbook fails without it ( see [SETUP-DATABASE.md](SETUP-DATABASE.md) ). The models in the registry are public, but an authenticated download avoids HuggingFace's anonymous rate limits.

## Install it

    cd ansible
    ansible-playbook -e deployments=bnekub03 -e app=vllm k8s_llm_bnekub03.yml
    python bin/llm.py engine set vllm
    python bin/llm.py model sync

The role is `ansible/roles/vllm`, the settings are `ansible/vars/vllm/bnekub03.vars.yml` and the model registry is
`ansible/vars/vllm/bnekub03-models.vars.yml`, which `llm.py model load NAME` edits like the other engines' registries.
Registry entries take: `model`, `image`, `context_length`, `gpu_memory_utilization`, `max_num_seqs`, `max_num_batched_tokens`,
`env`, `extra_args`, `downloads`, `patches` and the `litellm:` block.

`llm.py metric vllm` reads `/metrics` ( token counts, latencies, prefix-cache hit rate, draft acceptance ). There is no `speed vllm` yet:
vllm logs throughput as periodic summary lines, not per request, and I haven't seen the format here.

## Model formats

What vllm can load, from [its quantization docs](https://docs.vllm.ai/en/latest/features/quantization/) ( read 2026-12-22 ), with the 3090s ( Ampere, `sm_86` ) in mind:

| Format | On the 3090s | Notes |
|---|---|---|
| safetensors, unquantized ( BF16 / FP16 ) | yes | the normal case: a HuggingFace repo or a directory of one. I haven't looked this up in the docs above; it's the base case vllm is built around |
| AWQ | yes | |
| GPTQ ( GPTQModel ) | yes | |
| Marlin kernels ( GPTQ, AWQ, FP8, FP4 weights ) | yes | weight-only: Marlin always runs with 16-bit activations |
| compressed-tensors / LLM Compressor, INT8 W8A8 | yes | the Qwen4 checkpoint here is compressed-tensors INT4 ( W4A16 ), by its model card |
| bitsandbytes | yes | |
| FP8 W8A8 ( LLM Compressor ) | **no** | needs Ada or Hopper. On Ampere, vllm falls back to a weight-only kernel unless `VLLM_STRICT_QUANT_SCHEME=1`, which forbids that |
| GGUF | yes, but | see below |
| EXL2 / EXL3 ( tabbyapi, sonar ), `.ninfer`, UQFF ( mistralrs ) | **no** | not in vllm's list. That is why each engine here has its own registry of checkpoints, not one shared set |

**GGUF** is described by the vllm docs as "highly experimental and under-optimized at the moment, it might be incompatible with other features". They also say:

* GGUF support has moved to an out-of-tree plugin ( `vllm-gguf-plugin` ). I haven't checked whether the image used here includes it, so it may need installing ( for example in an init container, or a derived image );
* a model is given as a local `.gguf` file or as `repo_id:quant_type` ( `unsloth/Qwen3-0.6B-GGUF:Q4_K_M` );
* pass the **base model's** tokenizer with `--tokenizer`, because converting the GGUF's own is "time-consuming and unstable", and `--hf-config-path` if HuggingFace can't read the model's config;
* the docs show one `.gguf` file and don't say whether split files work, nor which architectures are covered.

For GGUF models, `strata` ( the one engine here built around it ) and `mistralrs` are the better-trodden paths. For a model the other engines can't run, vllm is the one to try first for AWQ, GPTQ and compressed-tensors, which is how the Qwen4 checkpoint is quantized.

## Qwen4-35B-A3B with DFlash2

The registry's one entry runs [Tech2wild/Qwen4-35B-A3B-W4A16-FP8PLE](https://huggingface.co/Tech2wild/Qwen4-35B-A3B-W4A16-FP8PLE) the way
[tonyd2wild/Qwen4-35B-A3B-RTX3090](https://github.com/tonyd2wild/Qwen4-35B-A3B-RTX3090) describes: two 3090s, RadixArk's DFlash2 draft model
for speculative decoding ( 7 draft tokens a step ), the `qwen4` tool-call and reasoning parsers, 262144 context.

That recipe's author reports 350-430 tok/sec single-stream on code and 185-200 on prose, with its W8-Dense variant of the checkpoint, on their rig
at 240W with NVLink. Those are their numbers, not independently checked, and not measured here. This entry serves the checkpoint as published
without the W8-Dense conversion ( `quant/quantize_dense_w8a16.py` in the recipe ), so expect it to be somewhat slower.

What the role does for it:

1. **Image.** The pinned build the recipe was made for: `vllm/vllm-openai@sha256:63a160da...` ( tag `qwen4` ). Qwen4 support is not in a vllm release.
2. **Init container `prepare`**, which uses the same image:
    * downloads the model and the drafter from HuggingFace into `/root/.cache/models/` on the PVC ( the model must be a plain directory
      because its 20.5GB n-gram table is read from disk at run time, and the drafter's path must contain `dflash` );
    * applies the patch ( below ).
3. **vllm container.** Copies the patched files over the stock ones, then `exec vllm serve`.
4. **NVLink.** `vllm_nvlink: true` sets `NCCL_P2P_LEVEL=NVL` and leaves vllm's custom all-reduce on; `false` sets `NCCL_P2P_DISABLE=1`,
   `NCCL_CUMEM_ENABLE=0` and `--disable-custom-all-reduce`, as the recipe's launch script does for cards without a bridge.

Start-up should take around 3.5 minutes with the files already on the PVC. The first start also downloads about 46GB, which will take much longer;
the pod's startup probe allows 30 minutes.

## Patches

A patch is an ordinary unified diff in `ansible/roles/vllm/files/patches/`, registered in `vllm_patch_library` ( role defaults ) with its sha256,
and switched on per model with `patches: [name]`. The patch the recipe uses is there as `qwen4-dflash2-taps`. It changes two of vllm's files:

* `vllm/models/qwen4_exp/nvidia/model.py`: the hidden-state taps the DFlash2 drafter reads, and a `quant_config` for the lm_head;
* `vllm/model_executor/models/config.py`: adds `dflash` to the speculative methods Qwen4 accepts.

How it is applied, the same way the recipe's `apply_dflash2_patch.sh` does it:

* The image is never rebuilt or modified. The init container finds the vllm package, copies the files named on the diff's `+++` lines out of
  the stock image, runs `patch -p1 --fuzz=0` on the copies ( a dry run first ), and byte-compiles them with the image's python.
* The vllm container then copies them over the stock files, in its own throwaway filesystem, just before it starts. A restart starts clean from
  the image again.
* If the diff doesn't apply, the init container stops with an error, and the pod stays in `Init:Error`: see `kubectl -n dev-vllm logs deploy/vllm -c prepare`.
  The patch was written for one build and `--fuzz=0` allows no drift, so **change the image and the patch together**.
* `.gitattributes` marks `files/patches/*` as `-text` so git never converts their line endings, and the role asserts each file's sha256 before it deploys,
  because a converted diff would otherwise only fail at `--fuzz=0` after the image was pulled.

To add another patch: put the diff in `files/patches/`, add it to `vllm_patch_library` with `sha256sum`, and list it in a model's `patches`.
Several patches on one model apply in order, and a file can be touched by more than one of them.

### Things I haven't been able to check

* Whether the image has its own `patch` command, or the init container installed it with `apt-get`. The deployment works either way; the `prepare` log would say "installing it" if it had to. ( The download and the patch both ran: the model files were fetched with `huggingface_hub`, and `dflash` is accepted, which it isn't without the patch. )
* The recipe's FP8-KV profile ( bigger KV pool, `--block-size 2304` ) is described in a comment in the registry, but isn't what is configured.
* The sizes: the PVC is a nominal 300Gi; the model is about 46GB plus the drafter and the caches.
* `bnenod05-local-path` is node-local disk, which suits the disk-offloaded n-gram table; if the PVC were on NFS, run-time reads of that table would be slow.

## Configure the model in litellm

`python bin/llm.py model sync` creates the litellm model `vllm-qwen4:35b-a3b-w4a16-dflash2` from the entry's `litellm:` block, pointing at
`http://web.dev-vllm.svc.cluster.local:8000/v1` with upstream name `local-vllm` ( the role's `vllm_served_model_name` ). Thinking is on by
default for this model; a request can send `"reasoning_effort": "none"`. Unlike sglang's entry there is no server-wide cap on thinking tokens.
