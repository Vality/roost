# Faster model loading on the 4-node cluster

Research note (2026-12-22). Why loading a 468 GiB checkpoint takes ~70 min, and what
can actually make it faster. Measured on the four cluster nodes (head `192.168.0.67` +
`192.168.0.200`, `.98`, `.80`), all with local NVMe.

## Where the time goes

The NAS (`192.168.0.10:/srv/models`, NFS 4.2 over TCP, 1 MiB `rsize`) is on the 10 GbE
LAN; every one of the 4 nodes reads its own copy of the checkpoint shards over that
single link, and the mount has no `nconnect` (one TCP connection per node).

Measured during the DeepSeek-V4.1 load (TP=4, 468 GiB, 48 shards):

| | number |
|---|---|
| per-node NFS RX while loading | 60–215 MB/s (head 169–182, others 60–215) |
| single-stream NFS read (warm) | 205–606 MB/s |
| 8 parallel NFS streams, one node | **1 024 MB/s total** (~820 Mbit/s per stream; the 10 GbE line caps it) |
| 4 nodes reading the same NAS file together | 325–583 MB/s each (~1.5 GB/s aggregate — the NAS serves in parallel) |
| local NVMe read (head) | **3.5–4.0 GB/s** |
| local NVMe write (head) | **~3.9 GB/s** |
| DeepSeek load progress | 22/48 shards at 22:50 → **~50 s/shard**, ~70 min total |

So the load is **NFS-bound, not disk- or GPU-bound**: local NVMe is ~18× faster than a
single NFS stream, and 4 nodes × 10 GbE gives ~1.5 GB/s aggregate from the NAS — the
~106 MB/s/shard (~70 min) is what vLLM's default loader gets when it pulls tiles
sequentially.

## What is already available in this vLLM build

`vllm/model_executor/model_loader/` in `/home/vality/vllm-venv` has several
loaders beyond the default:

- **`--safetensors-load-strategy prefetch`** (plus `--safetensors-prefetch-num-threads`,
  `--safetensors-prefetch-block-size`): reads checkpoints into the page cache in
  parallel threads **before** the workers load them — exactly the "parallel stream"
  number above (1 GB/s vs 200 MB/s on one node). The default (`None`) only
  auto-prefetches on Lustre/WekaFS, not NFS — so on NFS the current run is effectively
  `lazy`. `eager` reads each file fully into CPU RAM first (vLLM recommends it for
  NFS) but needs 468 GiB RAM — not available at TP=4 (116/119 GiB used). **`prefetch`
  is the cheap, no-infra win** for NFS.
- **`--load-format model_share`** (new in this build): copies *post-processed weights
  from a live peer vLLM engine* over Mooncake RDMA (`vllm/preload/model_share.py`,
  `ModelShareConfig(peers=[...], port=29700, token_file=...)`, `fallback=true` →
  disk). A warm engine seeds a new one. Needs the `mooncake` package + an RDMA
  transport (not installed in the venv; the usb4_rdma path works at 1.3 GB/s for
  64 MB messages and 9.7–19 Gb/s per rail, and peer_ipc is node-local only).
- **`--load-format runai_streamer` / `runai_streamer_sharded`**: parallel streaming
  reader (`runai_model_streamer` package not installed; pip-installable).
- **`modelexpress` loader** (`pip install modelexpress`): a weight-distribution
  service for vLLM; not installed.
- **`ipc_weight_cache_loader` / `model_share_loader` `peer_ipc`**: GPU/CPU IPC weight
  sharing, useful for a second engine on the same node (fast engine restarts), not
  cross-node.

## The real options, ranked (token cost of "doing it" vs the win)

1. **`--safetensors-load-strategy prefetch` + more threads** (config-only). Uses the
   10 GbE line fully per node (1 GB/s vs 200 MB/s): expect a 3–5× cut in the
   NFS-bound part of a load once AOT/torch.compile init is excluded. Cost: one flag,
   re-test on the Qwen 32k load first (takes minutes) before trusting it on DeepSeek.
2. **Local NVMe cache of hot checkpoints on all 4 nodes** (simple copy, no protocol
   change). Each node has 1.6–1.7 TB free; Qwen3-32B is 19 GiB (both already local),
   DeepSeek-V4.1 is 468 GiB (fits four times over, ~110 GiB/node). A load from local
   NVMe at 3.5–4 GB/s turns the 70-min NFS pull into a few minutes. The NAS is only
   needed for the initial one-time staging (`rsync`/`dd` of ~470 GiB per node, or a
   one-time `cp` from NAS; can be parallelised, and the four nodes can stage from the
   NAS concurrently at ~1.5 GB/s aggregate). Stale-checkpoint risk: compare a manifest
   hash (sha256sum of the safetensors headers or the `SHA256SUMS` file).
3. **NFS client tuning** for the NAS mount: `nconnect=8` (multiple TCP connections per
   mount, recommended for NFS 4.2 against one server) can lift a single-node stream
   from ~200 MB/s toward the 10 GbE line; mount option only (needs root on nodes) and
   benefits every load, not just this one.
4. **P2P between the boxes** (the question asked): the natural candidates are
   vLLM's `model_share` (Mooncake RDMA transport, peer engine seeds a new engine) or
   NCCL `broadcast` of the state dict between the 4 ranks after rank 0 reads each
   shard (vLLM already does a sharded broadcast through its distributed model
   loader; a custom broadcast after one reader is a patch). Given the measured LAN
   (1.5 GB/s aggregate from NAS, usb4_rdma 1.3 GB/s for big messages, TP=4's 10 KB
   all-reduce on the same fabric), P2P over the existing 10 GbE is ~equal to the NAS
   — **the win is local NVMe caching, not the transport**. P2P only matters if the
   NAS were much slower than the LAN or if models live on only one box.
5. **Distributed FS (the "maybe some kind of distributed fs" question)**: NFS with
   `nconnect` or a cacheable FS layer (fscache/cachefiles with `fsc` on the NFS mount
   — kernel module present, daemon `cachefilesd` not installed and `FSC` is `no` on
   the current mount; CephFS/Lustre/WekaFS would be a new cluster service). NFS +
   local NVMe cache gives the same effect with far less machinery: the kernel cache
   layer for NFS is the native "distributed FS cache" (needs `cachefilesd` and a
   cache dir on NVMe; worth a try as config-only, but `nconnect` + prefetch is
   simpler).
6. **RCCL/NCCL tuning for load-time broadcast** (if a P2P broadcast is written):
   `NCCL_ALGO=Tree` gave only ~9 % on tiny 10 KB messages; large-message bandwidth on
   this fabric is the 1.3 GB/s measured over 64 MB, so a broadcast is not faster than
   local NVMe reads.

Bottom line: **loads are NFS-bound; local NVMe caching (each node stages the
checkpoint once, 1.6 TB free) + vLLM's `prefetch` strategy are the two high-value
levers and need no kernel or transport work.** A P2P protocol (model_share/Mooncake)
or a distributed cache layer is interesting but over the 10 GbE LAN it buys little
over local copies; RDMA is bandwidth-good but only 1.3 GB/s for large messages.

## Reproduce the measurements

```bash
# single stream vs 8 parallel streams on one node
ssh vality@192.168.0.67 'D=/mnt/nas/models/Qwen3-32B-W4A16; F=($(ls $D/*.safetensors));
  time dd if=${F[0]} bs=4M count=64 iflag=direct of=/dev/null'
ssh vality@192.168.0.67 'D=/mnt/nas/models/Qwen3-32B-W4A16; F=($(ls $D/*.safetensors));
  t0=$(date +%s%N); for i in 0 1 2 3 4 5 6 7; do dd if=${F[$i]} bs=4M count=64 iflag=direct of=/dev/null & done;
  wait; t1=$(date +%s%N); echo $(( 8*64*4*1000/((t1-t0)/1000000) )) MB/s'
# local NVMe read / write
ssh vality@192.168.0.67 'time dd if=$(ls /home/vality/models/Qwen3-32B-W4A16/*.safetensors | head -1)
  bs=4M count=64 iflag=direct of=/dev/null'
# per-node NFS RX during a load (sampled over 5 s)
ssh vality@192.168.0.67 'r1=$(cat /sys/class/net/enp98s0/statistics/rx_bytes); sleep 5;
  r2=$(cat /sys/class/net/enp98s0/statistics/rx_bytes); echo $(( (r2-r1)/5/1024/1024 )) MB/s'
```
