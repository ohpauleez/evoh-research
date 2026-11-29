"""Archive primary references for the focused evolutionary/harness literature pass."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "references" / "papers"
MANIFEST = DEST / "evolutionary-harness-sources.json"
PAPERS = {
    "codeevolve": "2605.04677v1",
    "shinkaevolve": "2509.19349v1",
    "levi": "2605.09764v1",
    "loongflow": "2512.24077v1",
    "evoharness-rl": "2608.05446v2",
    "godel-agent": "2410.04444v4",
    "prime-agent": "2608.23552v1",
    "alpharesearch": "2511.08522v2",
}
REPOSITORIES = {
    "openevolve": "algorithmicsuperintelligence/openevolve",
    "shinkaevolve": "SakanaAI/shinkaevolve",
    "levi": "ttanv/levi",
    "loongflow": "baidu-baige/LoongFlow",
    "evoharness-rl": "EvoHarnessRL/EvoHarness-RL",
    "godel-agent": "Arvid-pku/Godel_Agent",
    "prime-agent": "PrimeIntellect-ai/prime-agent",
    "millennium-harness": "sahibzada-allahyar/Formal-Verification-RSI",
    "alpharesearch": "answers111/alpha-research",
}
DETAILS = {
    "openevolve": ["openevolve/database.py", "openevolve/evaluator.py", "openevolve/llm/ensemble.py"],
    "shinkaevolve": ["shinka/core/sampler.py", "shinka/core/novelty_judge.py", "shinka/llm/bandit_state.py"],
    "levi": ["levi/pool/cvt_map_elites.py", "levi/init/proxy_benchmark.py", "levi/pipeline/producer.py"],
    "loongflow": ["src/loongflow/agentsdk/memory/evolution/in_memory.py", "src/loongflow/agentsdk/memory/evolution/boltzmann.py", "agents/math_agent/planner/plan_agent.py"],
    "evoharness-rl": ["evoharness/workspace.py", "evoharness/evolver.py", "evoharness/rl/reward.py", "configs/train/common.yaml"],
    "godel-agent": ["src/agent_module.py", "src/goal_prompt.md"],
    "prime-agent": ["prime-agent-runtime/src/rlm/harness.py", "skills/refine/src/refine/__init__.py"],
    "millennium-harness": ["millennium_rsi/harness.py", "millennium_rsi/improve.py", "millennium_rsi/verify.py", "docs/RESULTS.md", "runs/rsi/smoke/archive.json"],
    "alpharesearch": ["evolve_agent/evaluator.py", "evolve_agent/reward_model.py"],
}
PAGES = {
    "prime-agent-blog": "https://www.primeintellect.ai/blog/prime-agent",
    "levi-project": "https://ttanv.github.io/levi/",
    "shinkaevolve-project": "https://sakanaai.github.io/ShinkaEvolve/",
}


def download(url, filename):
    """Keep successful originals, and never retain a partial HTTP response as evidence."""
    path = DEST / filename
    if not path.exists():
        pending = path.with_name(path.name + ".download")
        result = subprocess.run(
            ["curl", "-L", "--fail", "--silent", "--show-error", "--max-time", "60",
             "--header", "User-Agent: evoh-research", "--output", str(pending), url],
            capture_output=True, text=True,
        )
        if result.returncode:
            pending.unlink(missing_ok=True)
            raise RuntimeError(result.stderr.strip())
        pending.replace(path)
    return {"url": url, "file": filename,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def paper(item):
    name, identifier = item
    record = {"kind": "paper", "name": name, "version": identifier, "files": []}
    try:
        record["files"].append(download(
            f"https://arxiv.org/abs/{identifier}", f"{name}-{identifier}-abstract.html"))
        pdf = download(f"https://arxiv.org/pdf/{identifier}", f"{name}-{identifier}.pdf")
        if not (DEST / pdf["file"]).read_bytes().startswith(b"%PDF-"):
            raise RuntimeError("Downloaded response is not a PDF")
        record["files"].append(pdf)
        text = DEST / f"{name}-{identifier}.txt"
        result = subprocess.run(["pdftotext", "-layout", str(DEST / pdf["file"]), str(text)],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
        record["files"].append({"file": text.name, "derived_from": pdf["file"],
                                "sha256": hashlib.sha256(text.read_bytes()).hexdigest()})
    except Exception as error:
        record["error"] = str(error)
    return record


def repository(item):
    name, repo = item
    record = {"kind": "repository", "name": name, "repository": repo, "files": []}
    try:
        meta = download(f"https://api.github.com/repos/{repo}",
                        f"{name}-repository-2026-11-29.json")
        record["files"].append(meta)
        metadata = json.loads((DEST / meta["file"]).read_text())
        branch = metadata["default_branch"]
        head = download(f"https://api.github.com/repos/{repo}/commits/{branch}",
                        f"{name}-head-2026-11-29.json")
        record["files"].append(head)
        sha = json.loads((DEST / head["file"]).read_text())["sha"]
        record["commit"] = sha
        tree = download(f"https://api.github.com/repos/{repo}/git/trees/{sha}?recursive=1",
                        f"{name}-tree-{sha[:12]}.json")
        record["files"].append(tree)
        paths = [entry["path"] for entry in json.loads((DEST / tree["file"]).read_text())["tree"]
                 if entry["type"] == "blob"]
        readme = next((path for path in paths if path.lower() in ("readme.md", "readme.rst", "readme.txt")), None)
        if not readme:
            raise RuntimeError("No root README found")
        record["files"].append(download(f"https://raw.githubusercontent.com/{repo}/{sha}/{readme}",
                                        f"{name}-README-{sha[:12]}.txt"))
    except Exception as error:
        record["error"] = str(error)
    return record


def details(record):
    for path in DETAILS.get(record["name"], []):
        filename = f'{record["name"]}-source-{path.replace("/", "__")}-{record["commit"][:12]}.txt'
        try:
            saved = download(f'https://raw.githubusercontent.com/{record["repository"]}/{record["commit"]}/{path}', filename)
            saved["original_path"] = path
            if not any(item["file"] == filename for item in record["files"]):
                record["files"].append(saved)
        except Exception as error:
            record.setdefault("detail_errors", []).append({"path": path, "error": str(error)})
    return record


def retain_record(records, record):
    """Refresh a record while retaining previously archived detail files."""
    for index, previous in enumerate(records):
        if (previous["kind"], previous["name"]) == (record["kind"], record["name"]):
            files = {item["file"]: item for item in previous["files"]}
            files.update({item["file"]: item for item in record["files"]})
            record["files"] = list(files.values())
            records[index] = record
            return
    records.append(record)


if __name__ == "__main__":
    DEST.mkdir(parents=True, exist_ok=True)
    if "--details" in sys.argv:
        manifest = json.loads(MANIFEST.read_text())
        repos = [record for record in manifest["records"] if record["kind"] == "repository"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for record in pool.map(details, repos):
                print(record["name"], record.get("detail_errors", "source snapshots archived"), flush=True)
        for name, url in PAGES.items():
            retain_record(manifest["records"], {"kind": "web", "name": name,
                                              "files": [download(url, f"{name}-2026-11-29.html")]})
        retain_record(manifest["records"], paper(("continual-harness", "2605.09998v1")))
        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
        sys.exit(0)
    records = json.loads(MANIFEST.read_text())["records"] if MANIFEST.exists() else []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for record in pool.map(paper, PAPERS.items()):
            retain_record(records, record)
            print(record["name"], record.get("error", "paper archived"), flush=True)
        for record in pool.map(repository, REPOSITORIES.items()):
            retain_record(records, record)
            print(record["name"], record.get("error", record.get("commit")), flush=True)
    MANIFEST.write_text(json.dumps({"retrieved_at": datetime.now(timezone.utc).isoformat(),
                                    "records": records}, indent=2) + "\n")
    print(f"Manifest: {MANIFEST}", flush=True)
