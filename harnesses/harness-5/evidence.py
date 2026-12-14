"""Find related passages with different figures across the supplied source files."""

import math
import re
from collections import Counter, defaultdict
from itertools import combinations

WORD = re.compile(r"[a-z]{3,}")
FIGURE = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?%?(?![\w.])")


def linked_sources(sources: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Number source passages and return a bounded, lexical cross-reference index.

    All original text remains available to the model. Links are navigation hints.
    """
    blocks = []
    passages = []
    for name, contents in sources:
        lines = [line for line in contents.splitlines() if line.strip()]
        numbered = []
        for number, line in enumerate(lines, 1):
            numbered.append(f"[{number}] {line}")
            figures = set(FIGURE.findall(line))
            words = set(WORD.findall(line.lower()))
            if figures and len(words) >= 5:
                passages.append((name, number, words, figures))
        blocks.append({"text": f"Source file: {name}\n\n" + "\n".join(numbered)})

    frequencies = Counter(word for _, _, words, _ in passages for word in words)
    # Rare shared terms make stronger links than ubiquitous legal language.
    weights = {
        word: math.log1p(len(passages) / count) for word, count in frequencies.items()
    }
    totals = [sum(weights[w] for w in sorted(words)) for _, _, words, _ in passages]
    pairs = defaultdict(list)
    for i, j in combinations(range(len(passages)), 2):
        left, _, a, figures_a = passages[i]
        right, _, b, figures_b = passages[j]
        if left == right or figures_a == figures_b:
            continue
        shared = a & b
        if len(shared) < 5:
            continue
        score = sum(weights[w] for w in sorted(shared)) / math.sqrt(
            totals[i] * totals[j]
        )
        if score >= 0.28:
            pairs[left, right].append((score, i, j))

    links = []
    for matches in pairs.values():
        used = set()
        count = 0
        for _, i, j in sorted(matches, reverse=True):
            if i in used or j in used:
                continue
            left, ln, _, _ = passages[i]
            right, rn, _, _ = passages[j]
            links.append(f"{left} [{ln}] ↔ {right} [{rn}]")
            used.update((i, j))
            count += 1
            if count == 6:
                break
    if links:
        blocks.append(
            {
                "text": "Cross-references suggested by shared wording and differing figures. Verify meaning against the original passages.\n"
                + "\n".join(links)
            }
        )
    return blocks
