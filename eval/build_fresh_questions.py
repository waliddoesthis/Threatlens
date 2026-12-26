"""Generate coverage questions from two local corpora, never from a run's change report.

python eval/build_fresh_questions.py data/live-eval-2026-12-24
"""

import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED = 42
SOURCES = ("kev", "certfr")
IDENTIFIER = re.compile(r"\b(?:CVE|CERTFR|CWE)-", re.I)

# Only name weaknesses we can phrase succinctly. Related CWEs share one label.
WEAKNESSES = {
    20: "input validation flaws",
    22: "path traversal",
    23: "path traversal",
    24: "path traversal",
    41: "path normalization flaws",
    44: "path normalization flaws",
    78: "OS command injection",
    79: "cross-site scripting",
    89: "SQL injection",
    91: "XML injection",
    94: "code injection",
    95: "eval injection",
    116: "output escaping flaws",
    122: "heap buffer overflows",
    125: "out-of-bounds reads",
    184: "incomplete input blocklists",
    209: "error messages leaking data",
    285: "broken authorization",
    287: "authentication flaws",
    288: "authentication flaws",
    305: "authentication flaws",
    306: "missing authentication",
    338: "weak random number generation",
    345: "insufficient data authenticity checks",
    347: "signature verification flaws",
    362: "race conditions",
    416: "use after free",
    426: "untrusted search paths",
    434: "unrestricted file uploads",
    470: "unsafe reflection",
    502: "unsafe deserialization",
    601: "open redirects",
    611: "XML external entities",
    639: "broken authorization",
    787: "out-of-bounds writes",
    798: "hardcoded credentials",
    862: "broken authorization",
    863: "broken authorization",
    918: "server-side request forgery",
    943: "query injection",
    1188: "insecure defaults",
    1390: "authentication flaws",
}

# Normalize product aliases before grouping. Several older KEV entries have
# generic vendor/product metadata, but name the product in their summary.
ALIASES = {
    "exchange server": "Microsoft Exchange Server",
    "vcenter": "VMware vCenter",
    "micollab": "Mitel MiCollab",
    "barracuda networks email security gateway": "Barracuda Email Security Gateway",
    "barracuda email security gateway": "Barracuda Email Security Gateway",
    "monai label": "MONAI Label",
    "argo cd": "Argo CD",
    "cisco secure firewall": "Cisco ASA and FTD",
    "session smart conductor": "Juniper Session Smart Conductor and Router",
    "redcap": "REDCap",
    "chromium": "Google Chromium",
}

# Match all stated impacts when assigning gold. The first matching category
# supplies one description per new document, even for multi-impact advisories.
IMPACTS = {
    "exécution de code arbitraire à distance": "une exécution de code à distance",
    "élévation de privilèges": "une escalade de privilèges",
    "exécution de code arbitraire": "une exécution de code",
    "injection de code indirecte": "une faille XSS",
    "injection sql": "une injection SQL",
    "déni de service": "un risque de déni de service",
    "atteinte à la confidentialité": "une fuite de données",
    "contournement de la politique de sécurité": "un contournement des règles de sécurité",
    "contourner le mécanisme d'authentification": "un contournement de l’authentification",
}


def kev_terms(doc: dict) -> tuple[str, list[str]]:
    """Use product fields and weakness labels instead of paraphrasing the advisory."""
    meta = doc["metadata"]
    vendor, product = meta["vendor"], meta["product"]
    if not product.casefold().startswith(vendor.casefold()):
        product = f"{vendor} {product}"
    title = doc["title"].casefold()
    for token, name in ALIASES.items():
        if token in title:
            product = name
            break
    if "multiple " in product.casefold():
        product = ""
    types = []
    if "remote code execution" in title:
        types.append("remote code execution")
    if "command injection" in title:
        types.append("OS command injection")
    if "authorization bypass" in title:
        types.append("broken authorization")
    if "bypass authentication controls" in doc["text"].casefold():
        types.append("authentication flaws")
    for code in re.findall(r"CWE-(\d+)", doc["text"]):
        if label := WEAKNESSES.get(int(code)):
            types.append(label)
    if "missing authentication" in types:
        types.append("authentication flaws")
    return product, types


def certfr_terms(doc: dict) -> tuple[str, list[str]]:
    """Reject vendor-wide notices and truncated summaries with no identifiable impact."""
    product = doc["title"].partition(" dans ")[2].split(" (")[0].strip()
    if product.startswith("les produits ") or product == "le noyau Linux":
        product = ""
    body = doc["text"].casefold()
    return product, [label for phrase, label in IMPACTS.items() if phrase in body]


def build_questions(source: str, pinned: dict, live: dict) -> tuple[list[dict], dict]:
    """Seed from live-only IDs, but accept matches from either version of the source."""
    terms = kev_terms if source == "kev" else certfr_terms
    groups = defaultdict(set)
    for corpus in (pinned, live):
        for doc_id, doc in corpus.items():
            product, types = terms(doc)
            products = {product.casefold()}
            # Include specific products in broader queries, even if a multi-product
            # advisory is too vague to seed its own question.
            if (
                source == "kev"
                and "barracuda networks email security gateway" in doc["text"].casefold()
            ):
                products.add("barracuda email security gateway")
            if product == "le noyau Linux de Debian LTS":
                products.add("le noyau linux de debian")
            for label in types:
                for name in products:
                    groups[name, label].add(doc_id)

    questions, dropped = [], defaultdict(list)
    seen = set()
    for doc_id in sorted(live.keys() - pinned.keys()):
        ref = doc_id.split(":", 1)[1]
        exact = (
            f"Is {ref} exploited in the wild?"
            if source == "kev"
            else f"Que dit le CERT-FR dans {ref} ?"
        )
        questions.append({"type": "exact_id", "question": exact, "gold_ids": [doc_id]})
        product, types = terms(live[doc_id])
        if not product or IDENTIFIER.search(product):
            dropped["no specific product"].append(doc_id)
            continue
        if not types:
            dropped["no clear vulnerability type"].append(doc_id)
            continue
        key = product.casefold(), types[0]
        gold = groups[key]
        if gold <= pinned.keys():
            dropped["all gold already pinned"].append(doc_id)
            continue
        if len(gold) > 5:
            dropped["too broad (more than five matches)"].append(doc_id)
            continue
        if key in seen:
            dropped["duplicate product and type"].append(doc_id)
            continue
        seen.add(key)
        question = (
            f"Which KEV entries cover {types[0]} in {product}?"
            if source == "kev"
            else f"Quels avis du CERT-FR signalent {types[0]} dans {product} ?"
        )
        questions.append({"type": "description", "question": question, "gold_ids": sorted(gold)})

    for i, q in enumerate(questions, 1):
        q.update(id=f"fresh-{source}-{i:03}", source=source)
    return questions, dict(dropped)


def load_docs(root: Path, source: str) -> dict:
    """Use the normalized documents rather than raw upstream downloads."""
    with (root / "processed" / f"{source}.jsonl").open(encoding="utf-8") as f:
        return {doc["id"]: doc for doc in map(json.loads, f)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    root = parser.parse_args().snapshot.resolve()
    if not re.fullmatch(r"live-eval-\d{4}-\d{2}-\d{2}", root.name):
        parser.error("Use a dated live-eval-YYYY-MM-DD snapshot")
    pinned = HERE.parent / "data"
    manifest = json.loads((root / "manifest.json").read_bytes())
    meta = json.loads((root / "index/meta.json").read_bytes())
    if manifest["index_pending"] or not meta["complete"]:
        parser.error("The frozen index is incomplete")
    report = {
        "snapshot": root.name,
        "last_checked_at": manifest["last_checked_at"],
        "sources": {
            name: {key: entry[key] for key in ("ref", "documents", "sha256", "last_checked_at")}
            for name, entry in manifest["sources"].items()
        },
        "manifest_sha256": hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
        "pinned_chunks_sha256": json.loads((pinned / "index/meta.json").read_bytes())[
            "chunks_sha256"
        ],
        "chunks_sha256": meta["chunks_sha256"],
        "seed": SEED,
        "selection": {},
    }
    questions = []
    rng = random.Random(SEED)
    for source in SOURCES:
        old, new = load_docs(pinned, source), load_docs(root, source)
        rows, dropped = build_questions(source, old, new)
        report["selection"][source] = {
            "live_only": len(new.keys() - old.keys()),
            "counts": dict(Counter(row["type"] for row in rows)),
            "dropped_descriptions": dropped,
        }
        questions.extend(rows)
        for kind in ("exact_id", "description"):
            group = [q for q in rows if q["type"] == kind]
            print(source, kind, len(group))
            for q in rng.sample(group, min(5, len(group))):
                print(q["id"], q["question"], *q["gold_ids"])
    data = "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in questions).encode()
    report["questions_sha256"] = hashlib.sha256(data).hexdigest()
    (HERE / "questions_fresh.jsonl").write_bytes(data)
    (HERE / "results/fresh-questions.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
