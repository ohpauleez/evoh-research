# Ready-to-Run Cloud CUDA Probe Specification (Optional / Future Burst)

No paid cloud instance was launched during Item 1 (`total_spend_usd: $0.00`) because all primary local WSL2 ROCm `gfx1100` micro-benchmarks succeeded locally and no cloud credentials (`~/.aws/credentials`, `RUNPOD_API_KEY`, `VAST_API_KEY`) were configured on this host.

Use the bounded recipes below (≤ 60-minute dead-man timer, hard cap ≤ USD 10) if Item 2 or follow-on training bursts require Cloud CUDA measurements for:
1. **`causal-conv1d` + `flash-linear-attention` accelerated `Qwen3.5` / `Metis-4B`** throughput comparison;
2. **NVIDIA Nemotron Dory2.0 (4B)** on NVIDIA's pinned CUDA `llama.cpp` fork (`shan18/llama.cpp@nemotron-academia`, commit `c7a2009584dce855eb7dece379010e89f1ceb521`);
3. **MEM1 veRL PPO RL training** or **Muse Glimmer 1.5 (30B) BF16** (59.6 GB → requires 80–96 GB GPU such as RTX PRO 6000 MAX-Q).

## Option A — AWS EC2 (`g6.xlarge` L4 24 GB or `g6e.xlarge` L40S 48 GB)

```bash
# Preflight
aws sts get-caller-identity

# Launch with mandatory 60-minute auto-terminate dead-man switch
INSTANCE_ID=$(aws ec2 run-instances \
  --region us-east-1 \
  --image-id <AL2023_OR_UBUNTU_DEEP_LEARNING_CUDA_AMI> \
  --instance-type g6e.xlarge \
  --instance-initiated-shutdown-behavior terminate \
  --user-data '#!/bin/bash
shutdown -h +60' \
  --query 'Instances[0].InstanceId' --output text)

# After running work/h1-h2-memory-feasibility/scripts/{probe_rocm,bench_serving,bench_memo_lora,bench_state_and_idbd}.py:
aws ec2 terminate-instances --region us-east-1 --instance-ids "$INSTANCE_ID"
aws ec2 describe-instances --region us-east-1 --instance-ids "$INSTANCE_ID" \
  --query 'Reservations[].Instances[].State.Name' --output text
```

## Option B — RunPod / Vast.ai (L40/L40S 48 GB or RTX PRO 6000 MAX-Q 96 GB)

- Verify `RUNPOD_API_KEY` or `VAST_API_KEY` is exported in environment (never committed).
- Provision a single CUDA container (`pytorch/pytorch:2.5.1-cuda12.4-cudnn9-devel`), enforce a ≤ 60-minute auto-stop command `(sleep 3600 && kill 1) &`, run the identical benchmark scripts, download JSON outputs, invoke the provider destroy endpoint (`podTerminate` GraphQL mutation on `https://api.runpod.io/graphql` or `DELETE https://console.vast.ai/api/v0/instances/<ID>/`), and query instance status to confirm `terminated`/`deleted`.
