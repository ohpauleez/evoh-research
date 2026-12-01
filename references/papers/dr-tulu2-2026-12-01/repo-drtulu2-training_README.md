# DR Tulu 2 training

## Run General Web on one node

The [single-node recipe](configs/testing/two-gpu.toml) runs two optimizer steps with Qwen3.5-4B. One GPU trains and one serves rollouts. It uses the [release recipe’s](configs/general-web.toml) questions, search tools, and model-judged reward, with two questions and two rollouts per batch.

From `drtulu2-training/`, build the trainer for your runtime. Start the [training services](#training-services) and register the General Web corpus worker and judge. The release includes the General Web questions, prompts, search environment, and judge code.

| Runtime | Build | Train |
| --- | --- | --- |
| Native uv | `./install_scripts/build_uv.sh` | `./run_general_web.sh uv` |
| Docker | `./install_scripts/build_docker.sh` | `./run_general_web.sh docker` |
| Apptainer | `./install_scripts/build_apptainer.sh` | `./run_general_web.sh apptainer` |

For native training, use a Linux CUDA training host with Git, uv 0.11.1 or newer, a C++ compiler, and the CUDA 12.8 toolkit (including `nvcc`). Set `CUDA_HOME` if the toolkit is outside the default CUDA path. Training also needs a compatible NVIDIA driver. The build installs Python 3.12 dependencies in `.prime-rl/.venv`. Start the native tools with `./launch_services.sh uv` in a separate shell.

Append `--dry-run` to the training command to resolve the configs. The launcher prints the output directory for each run.

## Training services

Build the local datastore for your training stage using the [Hugging Face index builder](../drtulu2-client/README.md#build-an-index-and-test-the-services).

Start the gateway, Redis, and 32 terminal workers on the orchestrator node. Set `LOCAL_SEARCH_SERVICE_NAME` to the registered name of your General Web corpus worker before launch. The recipe requests `localsearch:general-web` and a separate `Qwen/Qwen3.8-27B` judge through the gateway at `http://127.0.0.1:1212`.

| Runtime | Start | Stop |
| --- | --- | --- |
| Docker | `docker compose up -d` | `docker compose down` |
| Apptainer | `./launch_services.sh apptainer` | Ctrl-C |
| Native | `./launch_services.sh uv` | Ctrl-C |

Native mode needs uv, Redis, and the workload’s terminal utilities on the host. Set `TERMINAL_REPLICAS` to change the worker count. For live-web search, export `SERPER_API_KEY` and `JINA_API_KEY`, then add `--web` to the script or use `docker compose --profile web up -d`. Check the live-web stack with `python3 tests/smoke_web_services.py`.

## Submit multi-node training

The final checkpoint is [allenai/DR-Tulu2-4B](https://huggingface.co/allenai/DR-Tulu2-4B). The release recipes run in checkpoint order: [General Web](configs/general-web.toml), [Finance](configs/finance.toml), then [Science](configs/science.toml). Each published environment includes `questions.jsonl`, a document corpus, and a BM25 index. The General Web recipe bundles 1,215 training rows. The published [General Web](https://huggingface.co/datasets/allenai/dr-tulu2-web) dataset contains 1,131 questions. Mount `questions.jsonl` from [Finance](https://huggingface.co/datasets/allenai/dr-tulu2-finance) for Finance and from [Science](https://huggingface.co/datasets/allenai/dr-tulu2-science) for Science at the dataset paths in their recipes, set the starting checkpoint paths, and choose a fresh shared output directory.

**Slurm with Apptainer**

```bash
./deploy_slurm.sh configs/general-web.toml "$SHARED/runs/general-web" \
  --image "$SHARED/images/drtulu2-training.sif" --partition "$PARTITION"
```

**Beaker** uses the [workload YAMLs](deployment/beaker/). Set `BEAKER_TRAINING_IMAGE` to your built image ID.

```bash
./deploy_beaker.sh configs/general-web.toml "/weka/$USER/runs/general-web"
```

Both commands accept `--dry-run`. For a smaller allocation, use [the two-node General Web recipe](configs/testing/two-node.toml).
