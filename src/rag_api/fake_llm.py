"""Stand-in for the language model: no key, no cost, always the same reply.

Only the writing is fake. The question is still embedded and searched in pgvector, so the
citation in the reply is the article that retrieval really ranked first.
"""

import re

from aprag.agent import COVERAGE_LABEL, GRADER_SYSTEM
from aprag.llm import Completion

_FIRST_EXCERPT_RE = re.compile(r"\[1\] .*?, (Art\. [\w-]+|Anexo)[^\n]*\n(.*?)(?:\n|$)")


class FakeLLM:
    model = "fake"

    def complete(self, system: str, prompt: str, max_tokens: int = 1024) -> Completion:
        if system == GRADER_SYSTEM:
            text = "RELEVANTES: 1"
        else:
            match = _FIRST_EXCERPT_RE.search(prompt)
            text = (
                f"{COVERAGE_LABEL}: sim\n[modelo falso] Trecho mais próximo, {match[1]}: {match[2][:200]}"
                if match
                else f"{COVERAGE_LABEL}: não"
            )
        return Completion(text, 0, 0, 0.0, self.model, "fake")
