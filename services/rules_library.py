"""Read-only, edition-scoped SRD retrieval. No model text can become a citation."""
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

PACKS = ("dnd-srd-5.1", "dnd-srd-5.2.1", "dnd-4e-phb")
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "data" / "rules_packs"
STOP = set("a an the and or of to in on for from with is are do does how what when can i my me you your it its this that rule rules dnd d dragons dungeon dungeons srd work works explain tell please about use using 2014 2024 5e 4e 4th fourth edition 5 1 2".split())


def terms(text):
    return [word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in STOP]


def explicit_edition(question):
    old = bool(re.search(r"\b2014\b|\b(?:srd\s*)?5\.1\b", question, re.I))
    new = bool(re.search(r"\b2024\b|\b(?:srd\s*)?5\.2(?:\.1)?\b|\b5\.5e\b", question, re.I))
    fourth = bool(re.search(r"\b(?:4e|4th(?: edition)?|fourth edition)\b", question, re.I))
    if sum((old, new, fourth)) > 1:
        return "conflict"
    return PACKS[2] if fourth else PACKS[0] if old else PACKS[1] if new else None


def is_rules_request(question, profile=None):
    return bool(explicit_edition(question) or re.search(r"\bd&d\b|\bdnd\b|\bdungeons\s+and\s+dragons\b|\bsrd\b|\bpathfinder\b|\bfallout\b", question, re.I)
                or (profile and re.search(r"\brules?\b|\badvantage\b|\bdisadvantage\b|\bexhaustion\b|\bgrappl\w*\b|\bconcentration\b|\bsaving throw\b|\bspell slots?\b|\blong rest\b|\bshort rest\b|\binitiative\b|\bsecond wind\b|\bhealing surge\b|\bcombat advantage\b|\battack\b|\bdamage\b|\bpower\b", question, re.I)))


class RulesLibrary:
    def __init__(self, root=DEFAULT_ROOT):
        self.root = Path(root)
        self.loaded = {}

    def load(self, pack_id):
        if pack_id not in PACKS:
            raise ValueError("Unavailable rules pack")
        if pack_id in self.loaded:
            return self.loaded[pack_id]
        folder = self.root / pack_id
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        data = (folder / "chunks.json").read_bytes()
        if manifest["id"] != pack_id or manifest["license"] != ("User-provided" if pack_id == "dnd-4e-phb" else "CC-BY-4.0"):
            raise ValueError("Invalid rules manifest")
        if hashlib.sha256(data).hexdigest() != manifest["chunks_sha256"]:
            raise ValueError("Rules text integrity check failed")
        if hashlib.sha256((folder / "source.pdf").read_bytes()).hexdigest() != manifest["pdf_sha256"]:
            raise ValueError("Rules source integrity check failed")
        chunks = json.loads(data)
        if not chunks or len(chunks) != manifest["chunks"]:
            raise ValueError("Invalid rules passages")
        counts = []
        frequency = Counter()
        for chunk in chunks:
            if not isinstance(chunk["page"], int) or not 1 <= chunk["page"] <= manifest["pages"]:
                raise ValueError("Invalid source page")
            count = Counter(terms(chunk["text"]))
            counts.append(count)
            frequency.update(count.keys())
        self.loaded[pack_id] = manifest, chunks, counts, frequency
        return self.loaded[pack_id]

    def search(self, pack_id, question, limit=5):
        manifest, chunks, counts, frequency = self.load(pack_id)
        query = set(terms(question))
        if not query:
            return manifest, []
        # Require every meaningful query term somewhere in this pack. Unknown
        # entities must not produce an unrelated generic rules answer.
        if any(term not in frequency for term in query):
            return manifest, []
        ranked = []
        for index, count in enumerate(counts):
            matched = query.intersection(count)
            if len(matched) < max(1, math.ceil(len(query) * .65)):
                continue
            score = sum(math.log(1 + len(chunks) / frequency[t]) *
                        count[t] / (count[t] + 1.2 * (.25 + .75 * sum(count.values()) / 80))
                        for t in matched)
            if query.issubset(set(terms(chunks[index]["text"].split('.')[0][:50]))):
                score *= 2
            if chunks[index]["text"].lower().startswith(" ".join(sorted(query))):
                score *= 3
            ranked.append((score, index))
        return manifest, [dict(chunks[index], id=index) for _, index in sorted(ranked, reverse=True)[:limit]]

    @staticmethod
    def render(manifest, passages):
        if not passages:
            return f"{manifest['title']}: I couldn't find supporting passages in this loaded rulebook. It does not contain every published rule. Please name the exact rule or topic."
        # Quotes, not model-authored rules: enforce source-only output and URLs.
        lines = [f"**{manifest['title']}** â€” relevant source excerpts:"]
        for passage in passages[:1]:
            text = passage["text"][:1000]
            if len(passage["text"]) > 1000:
                text = text.rsplit(" ", 1)[0] + " â€¦"
            if manifest["id"] == "dnd-4e-phb":
                lines.append(f"> {text}\nPlayer’s Handbook (4e), PDF page {passage['page']}.")
                continue
            lines.append(f"> {text}\n[PDF page {passage['page']}]({manifest['source_url']}#page={passage['page']})")
        lines.append(manifest["attribution"])
        lines.append("Extracted text; whitespace normalized. Excerpts may omit surrounding context.")
        return "\n\n".join(lines)
