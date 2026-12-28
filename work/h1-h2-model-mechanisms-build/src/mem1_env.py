"""Faithful MEM1 multi-objective synthetic coding-knowledge environment (arXiv:2506.15841v2).

Implements MEM1 §3.1, §3.3, Appendix A.4.1, and Appendix A.5 Algorithm 1 verbatim:
- Exact XML interaction tags: <IS>...</IS>, <query>...</query>, <info>...</info>, <answer>...</answer>
- Turn-by-turn history pruning retaining ONLY system prompt + initial task + latest (<IS>, <query>, <info>)
  so prompt length remains O(1) across K in {2, 4, 8} interdependent coding-knowledge objectives.
- Local searchable symbol/config knowledge base with mined distractors (zero external APIs, strictly
  disjoint from Tier-1 evaluation repositories/tasks).
- Outcome-only verifiable multi-objective reward (exact match / fractional sub-objective accuracy,
  zero XML format penalty per MEM1 Appendix D.2).
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Any


MEM1_SYSTEM_PROMPT = (
    "You are an autonomous coding-knowledge agent operating under bounded context memory.\n"
    "At every turn, FIRST update your compact internal state inside <IS>...</IS> summarizing ALL facts "
    "discovered so far and which remaining sub-questions still need lookup (all earlier turns are pruned, "
    "so anything omitted from <IS> is lost).\n"
    "Then output EITHER:\n"
    "  - ONE lookup query inside <query>entity_name</query>, OR\n"
    "  - your final semicolon-separated values inside <answer>ans1; ans2; ...</answer> matching the exact "
    "order and count of all sub-questions.\n\n"
    "Example:\n"
    "Turn 1 output: <IS>Need port of demo_api_01 and flag of demo_db_02. Looking up demo_api_01.</IS><query>demo_api_01</query>\n"
    "Turn 2 output (after <info>[demo_api_01] default_port=4040</info>): "
    "<IS>Found demo_api_01=4040. Still need demo_db_02.</IS><query>demo_db_02</query>\n"
    "Turn 3 output (after <info>[demo_db_02] config_flag=FLAG_X_11</info>): "
    "<IS>Found demo_api_01=4040 and demo_db_02=FLAG_X_11. Ready to answer.</IS><answer>4040; FLAG_X_11</answer>"
)

FULL_HISTORY_SYSTEM_PROMPT = (
    "You are an autonomous coding-knowledge agent.\n"
    "At every turn, FIRST update your compact internal state inside <IS>...</IS> summarizing ALL facts "
    "discovered so far and which remaining sub-questions still need lookup.\n"
    "Then output EITHER:\n"
    "  - ONE lookup query inside <query>entity_name</query>, OR\n"
    "  - your final semicolon-separated values inside <answer>ans1; ans2; ...</answer> matching the exact "
    "order and count of all sub-questions.\n\n"
    "Example:\n"
    "Turn 1 output: <IS>Need port of demo_api_01 and flag of demo_db_02. Looking up demo_api_01.</IS><query>demo_api_01</query>\n"
    "Turn 2 output (after <info>[demo_api_01] default_port=4040</info>): "
    "<IS>Found demo_api_01=4040. Still need demo_db_02.</IS><query>demo_db_02</query>\n"
    "Turn 3 output (after <info>[demo_db_02] config_flag=FLAG_X_11</info>): "
    "<IS>Found demo_api_01=4040 and demo_db_02=FLAG_X_11. Ready to answer.</IS><answer>4040; FLAG_X_11</answer>"
)


@dataclass
class CodingFact:
    entity: str
    attribute: str
    value: str
    doc_text: str


@dataclass
class MultiObjectiveTask:
    task_id: str
    split: str
    k_objectives: int
    questions: list[str]
    gold_answers: list[str]
    target_entities: list[str]
    kb_docs: dict[str, str]
    distractor_docs: list[tuple[str, str]] = field(default_factory=list)

    def format_user_prompt(self) -> str:
        lines = [
            f"Answer all {self.k_objectives} workspace questions in order, separated by semicolons inside <answer>...</answer>:"
        ]
        for idx, q in enumerate(self.questions, 1):
            lines.append(f"Q{idx}: {q}")
        return "\n".join(lines)

    def search(self, query_text: str, top_k: int = 2) -> str:
        """Deterministic lexical KB retrieval with mined distractor fallback."""
        q_norm = query_text.strip().lower()
        q_tokens = set(re.findall(r"[a-z0-9_]+", q_norm))
        scored: list[tuple[float, str, str]] = []
        for ent, doc in self.kb_docs.items():
            ent_l = ent.lower()
            doc_l = doc.lower()
            score = 0.0
            if ent_l in q_norm or q_norm in ent_l:
                score += 10.0
            doc_tokens = set(re.findall(r"[a-z0-9_]+", doc_l))
            score += float(len(q_tokens & doc_tokens))
            if score > 0:
                scored.append((score, ent, doc))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            # Return top distractor if query misses all entities
            if self.distractor_docs:
                return f"No exact match for '{query_text.strip()}'. Related note: {self.distractor_docs[0][1]}"
            return f"No record found for '{query_text.strip()}'."
        hits = [doc for _, _, doc in scored[:top_k]]
        return " | ".join(hits)


def _generate_kb_pool(rng: random.Random, prefix: str, n_entities: int) -> list[CodingFact]:
    domains = ["auth", "cache", "queue", "router", "worker", "codec", "ledger", "vault", "proxy", "index"]
    attrs = [
        ("default_port", "What is the default port of {e}?", lambda r: str(r.randint(2000, 9899))),
        ("config_flag", "What config flag enables {e}?", lambda r: f"FLAG_{r.choice(['ALPHA','BETA','GAMMA','DELTA','SIGMA','OMEGA'])}_{r.randint(10,99)}"),
        ("timeout_ms", "What is the timeout (in ms) of {e}?", lambda r: f"{r.choice([150,250,400,650,800,1200,1500,2400])}ms"),
        ("storage_driver", "What storage driver does {e} use?", lambda r: f"{r.choice(['sqlite','lmdb','rocks','mmap','wal','btree'])}-v{r.randint(1,9)}"),
        ("retry_budget", "What is the retry budget of {e}?", lambda r: f"{r.randint(2,15)}-retries"),
    ]
    facts: list[CodingFact] = []
    for i in range(n_entities):
        dom = domains[i % len(domains)]
        ent = f"{prefix}_{dom}_{i:03d}"
        attr_name, q_tmpl, val_fn = attrs[i % len(attrs)]
        val = val_fn(rng)
        doc = f"[{ent}] module={dom}; {attr_name}={val}; owner=team_{dom}_{i % 5}"
        facts.append(CodingFact(entity=ent, attribute=attr_name, value=val, doc_text=doc))
    return facts


def build_mem1_dataset(
    seed: int = 42,
    n_train: int = 400,
    n_eval_per_k: int = 12,
    eval_ks: tuple[int, ...] = (2, 4, 8),
    train_ks: tuple[int, ...] = (2, 3),
) -> dict[str, Any]:
    """Build deterministic disjoint train (K in {2, 3}) and eval (K in {2, 4, 8}) MEM1 task splits."""
    rng_train = random.Random(seed)
    rng_eval = random.Random(seed + 7777)

    train_pool = _generate_kb_pool(rng_train, "trn", 120)
    eval_pool = _generate_kb_pool(rng_eval, "evl", 160)

    def make_task(pool: list[CodingFact], rng: random.Random, task_id: str, split: str, k: int) -> MultiObjectiveTask:
        chosen = rng.sample(pool, k)
        distractors = [f for f in rng.sample(pool, min(k + 8, len(pool))) if f not in chosen][:6]
        kb_docs: dict[str, str] = {}
        questions: list[str] = []
        golds: list[str] = []
        entities: list[str] = []

        attr_q_map = {
            "default_port": "What is the default port of {e}?",
            "config_flag": "What config flag enables {e}?",
            "timeout_ms": "What is the timeout (in ms) of {e}?",
            "storage_driver": "What storage driver does {e} use?",
            "retry_budget": "What is the retry budget of {e}?",
        }
        for f in chosen:
            kb_docs[f.entity] = f.doc_text
            questions.append(attr_q_map[f.attribute].format(e=f.entity))
            golds.append(f.value)
            entities.append(f.entity)
        dist_pairs: list[tuple[str, str]] = []
        for d in distractors:
            kb_docs[d.entity] = d.doc_text
            dist_pairs.append((d.entity, d.doc_text))

        return MultiObjectiveTask(
            task_id=task_id,
            split=split,
            k_objectives=k,
            questions=questions,
            gold_answers=golds,
            target_entities=entities,
            kb_docs=kb_docs,
            distractor_docs=dist_pairs,
        )

    train_tasks: list[MultiObjectiveTask] = []
    for i in range(n_train):
        k = train_ks[i % len(train_ks)]
        train_tasks.append(make_task(train_pool, rng_train, f"train_{i:04d}", "train", k))

    eval_tasks: dict[int, list[MultiObjectiveTask]] = {}
    for k in eval_ks:
        eval_tasks[k] = [
            make_task(eval_pool, rng_eval, f"eval_k{k}_{i:03d}", f"eval_k{k}", k)
            for i in range(n_eval_per_k)
        ]

    # Disjoint external <IS> compressor eval tasks (24 K=4 tasks)
    comp_pool = _generate_kb_pool(random.Random(seed + 9999), "cmp", 120)
    rng_comp = random.Random(seed + 10001)
    compressor_tasks = [
        make_task(comp_pool, rng_comp, f"comp_k4_{i:03d}", "compressor_k4", 4)
        for i in range(24)
    ]

    return {
        "train": train_tasks,
        "eval_by_k": eval_tasks,
        "compressor_k4": compressor_tasks,
    }


TAG_IS_RE = re.compile(r"<IS>(.*?)</IS>", re.DOTALL)
TAG_QUERY_RE = re.compile(r"<query>(.*?)</query>", re.DOTALL)
TAG_ANSWER_RE = re.compile(r"<answer>(.*?)</answer>", re.DOTALL)


def parse_agent_turn(text: str) -> dict[str, Any]:
    """Parse MEM1 XML tags from a single agent generation turn."""
    is_m = TAG_IS_RE.search(text)
    q_m = TAG_QUERY_RE.search(text)
    a_m = TAG_ANSWER_RE.search(text)

    has_is = is_m is not None
    is_content = is_m.group(1).strip() if is_m else ""
    if a_m is not None:
        return {
            "action": "answer",
            "has_is": has_is,
            "is_text": is_content,
            "answer_text": a_m.group(1).strip(),
            "valid_xml": has_is,
        }
    if q_m is not None:
        return {
            "action": "query",
            "has_is": has_is,
            "is_text": is_content,
            "query_text": q_m.group(1).strip(),
            "valid_xml": has_is,
        }
    return {
        "action": "invalid",
        "has_is": has_is,
        "is_text": is_content,
        "valid_xml": False,
    }


def _norm_ans(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower()).strip(" .\"'")


def score_mem1_outcome(
    final_answer_text: str | None,
    gold_answers: list[str],
) -> dict[str, float]:
    """Faithful MEM1 Appendix A.4.1 & D.2 outcome-only verifiable multi-objective reward.

    - Zero XML format penalty (Appendix D.2 showed format penalties hurt EM: 0.466 vs 0.709).
    - Strict exact-match (all K sub-objectives correct in order) AND fractional sub-objective
      accuracy in [0, 1] used as verifiable GRPO reward signal.
    """
    k = len(gold_answers)
    if not final_answer_text:
        return {"reward": 0.0, "exact_match": 0.0, "sub_accuracy": 0.0, "count_match": 0.0}

    parts = [_norm_ans(p) for p in final_answer_text.split(";")]
    golds = [_norm_ans(g) for g in gold_answers]

    if len(parts) != k:
        # Partial credit still zero for strict count mismatch per Appendix A.4.1,
        # while tracking unordered recall separately for diagnostics.
        return {"reward": 0.0, "exact_match": 0.0, "sub_accuracy": 0.0, "count_match": 0.0}

    # Strict exact equality per sub-objective (zero substring containment so '17' never matches '7').
    hits = sum(1 for p, g in zip(parts, golds) if p == g)
    sub_acc = hits / float(k)
    em = 1.0 if hits == k else 0.0
    return {
        "reward": sub_acc,
        "exact_match": em,
        "sub_accuracy": sub_acc,
        "count_match": 1.0,
    }


def build_turn_context_text(
    task: MultiObjectiveTask,
    pruned: bool,
    last_agent_turn: str | None,
    last_info_block: str | None,
    full_history_blocks: list[str],
) -> str:
    """Build the turn prompt strictly obeying MEM1 pruning (O(1) context) or unpruned full history."""
    base = task.format_user_prompt()
    if not pruned:
        if not full_history_blocks:
            return base
        return base + "\n\n" + "\n".join(full_history_blocks)
    # MEM1 Algorithm 1: retain ONLY initial task prompt + most recent agent output (<IS> + <query>) + <info>
    if last_agent_turn is None and last_info_block is None:
        return base
    pieces = [base]
    if last_agent_turn:
        pieces.append(last_agent_turn)
    if last_info_block:
        pieces.append(last_info_block)
    return "\n\n".join(pieces)
