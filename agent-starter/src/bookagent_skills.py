"""Request-scoped, instruction-only Skills for the Bookview Agent."""

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .structured_logging import estimate_text_tokens, event


@dataclass(frozen=True)
class SkillDefinition:
    name: str
    description: str
    description_zh: str
    keywords: tuple[str, ...]
    path: str
    enabled: bool = True


@dataclass(frozen=True)
class SkillMatch:
    name: str
    method: str


SKILL_REGISTRY = (
    SkillDefinition(
        name="book-discovery",
        description="Search and discover books in the user's visible collection.",
        description_zh="搜索和发现当前用户可见书架中的图书。",
        keywords=(
            "find books", "search books", "book search", "books about",
            "discover books", "look for a book", "catalog search",
            "找书", "搜书", "搜索图书", "查找图书", "有哪些书", "找一些书",
            "书籍搜索", "书目查询", "有哪些小说", "有哪些科普书",
            "有哪些人工智能方面的书",
            "最近有什么值得看的书",
        ),
        path="book-discovery/SKILL.md",
    ),
    SkillDefinition(
        name="collection-analysis",
        description="Analyze collection size, categories, and requested activity.",
        description_zh="分析用户可见藏书数量、分类及明确询问的阅读活动。",
        keywords=(
            "analyze my collection", "collection analysis", "collection statistics",
            "how many books", "books in my collection", "library statistics",
            "书架统计", "藏书统计", "藏书分析", "分析藏书", "我的藏书",
            "了解一下自己的书架情况", "我收藏的书主要有哪些类型",
            "书籍总数", "有多少本书",
            "分类统计", "藏书分类", "阅读人数排名", "阅读故事数",
        ),
        path="collection-analysis/SKILL.md",
    ),
    SkillDefinition(
        name="reading-recommendation",
        description="Recommend books using visible collection and reading preferences.",
        description_zh="依据用户可见藏书和阅读偏好推荐图书。",
        keywords=(
            "recommend books", "book recommendations", "reading recommendations",
            "suggest a book", "suggest books", "what should i read",
            "should i read", "worth reading", "值得看的书",
            "推荐书", "推荐图书", "书籍推荐", "读什么书", "有什么好书推荐",
            "给我推荐", "推荐几本", "最近有什么值得看的书",
            "推荐下一本书", "推荐一本书", "推荐一本", "下一本读什么",
            "接下来读什么", "根据我的阅读记录推荐", "结合阅读历史推荐",
        ),
        path="reading-recommendation/SKILL.md",
    ),
    SkillDefinition(
        name="reading-history",
        description="Answer questions about the requesting member's reading records.",
        description_zh="回答当前成员本人阅读记录相关问题。",
        keywords=(
            "reading history", "my reading records", "what have i read",
            "books i've read", "reading progress", "finished reading",
            "what have i already finished", "what have i already read",
            "阅读历史", "阅读记录", "读过哪些书", "我读过", "读书进度",
            "阅读进度", "已读完", "读完了哪些", "之前读过哪些书",
            "孩子最近读书的情况",
        ),
        path="reading-history/SKILL.md",
    ),
)

_REGISTRY_BY_NAME = {definition.name: definition for definition in SKILL_REGISTRY}
if len(_REGISTRY_BY_NAME) != len(SKILL_REGISTRY):
    raise ValueError("BookAgent Skill names must be unique.")
_SKILL_ROOT = Path(__file__).resolve().parent.parent / "skills"
MAX_LOADED_SKILLS = 4
MAX_SKILL_FILE_BYTES = 12_000
MAX_SKILL_INSTRUCTION_TOKENS = 2_400
MAX_DYNAMIC_LOAD_ATTEMPTS = 3


def _normalize(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.casefold(), flags=re.UNICODE).strip()


def match_skills(query: str) -> list[SkillMatch]:
    """Match enabled Skills with lightweight multilingual phrase rules."""
    normalized_query = _normalize(query)
    matches = []
    for definition in SKILL_REGISTRY:
        if not definition.enabled:
            continue
        keywords = any(
            _normalize(value) in normalized_query
            for value in definition.keywords
        )
        if keywords:
            matches.append(SkillMatch(definition.name, "keyword_rule"))
            continue
        descriptions = (
            definition.description,
            definition.description_zh,
        )
        if any(
            _normalize(value) in normalized_query
            for value in descriptions
        ):
            matches.append(SkillMatch(definition.name, "description_match"))
    return matches


def _safe_skill_name(name: object) -> str:
    return name if isinstance(name, str) and name in _REGISTRY_BY_NAME else "unknown"


class SkillLoader:
    """Loads registered instructional content while enforcing request budgets."""

    def __init__(self):
        self.loaded: dict[str, str] = {}
        self.instruction_tokens = 0
        self.dynamic_attempts = 0

    def load_initial(self, match: SkillMatch) -> dict:
        return self._load(
            match.name,
            load_source="initial_match",
            match_method=match.method,
        )

    def load_dynamic(self, name: object) -> dict:
        self.dynamic_attempts += 1
        skill_name = _safe_skill_name(name)
        if self.dynamic_attempts > MAX_DYNAMIC_LOAD_ATTEMPTS:
            return self._failure(
                skill_name, "dynamic_tool", "dynamic_tool", "SKILL_LOAD_LIMIT",
                "The dynamic Skill request limit was reached.",
            )
        if not isinstance(name, str):
            return self._failure(
                skill_name, "dynamic_tool", "dynamic_tool", "INVALID_SKILL_NAME",
                "A registered Skill name is required.",
            )
        return self._load(
            name,
            load_source="dynamic_tool",
            match_method="dynamic_tool",
        )

    def _load(self, name: str, *, load_source: str, match_method: str) -> dict:
        started = time.perf_counter()
        skill_name = _safe_skill_name(name)
        definition = _REGISTRY_BY_NAME.get(name)
        if definition is None or not definition.enabled:
            return self._failure(
                skill_name, load_source, match_method, "SKILL_UNAVAILABLE",
                "The requested Skill is unavailable.",
                started=started,
            )
        if name in self.loaded:
            event(
                logging.INFO,
                "agent.bookview.skill.loaded",
                "BookAgent Skill already loaded",
                skill_name=name,
                load_source=load_source,
                match_method=match_method,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                status="already_loaded",
            )
            return {"ok": True, "skill_name": name, "status": "already_loaded"}
        if len(self.loaded) >= MAX_LOADED_SKILLS:
            return self._failure(
                name, load_source, match_method, "SKILL_COUNT_LIMIT",
                "The maximum number of loaded Skills was reached.",
                started=started,
            )

        path = (_SKILL_ROOT / definition.path).resolve()
        try:
            path.relative_to(_SKILL_ROOT.resolve())
            instructions_bytes = path.read_bytes()
            if len(instructions_bytes) > MAX_SKILL_FILE_BYTES:
                raise ValueError("size")
            instructions = instructions_bytes.decode("utf-8")
        except (OSError, UnicodeError, ValueError):
            return self._failure(
                name, load_source, match_method, "SKILL_FILE_INVALID",
                "The registered Skill instructions could not be loaded.",
                started=started,
            )

        instruction_tokens = estimate_text_tokens(instructions)
        if self.instruction_tokens + instruction_tokens > MAX_SKILL_INSTRUCTION_TOKENS:
            return self._failure(
                name, load_source, match_method, "SKILL_BUDGET_EXCEEDED",
                "The Skill instruction token budget would be exceeded.",
                started=started,
            )
        self.loaded[name] = instructions
        self.instruction_tokens += instruction_tokens
        event(
            logging.INFO,
            "agent.bookview.skill.loaded",
            "BookAgent Skill loaded",
            skill_name=name,
            load_source=load_source,
            match_method=match_method,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            status="loaded",
        )
        return {
            "ok": True,
            "skill_name": name,
            "status": "loaded",
        }

    @staticmethod
    def _failure(
        skill_name: str,
        load_source: str,
        match_method: str,
        error_code: str,
        message: str,
        *,
        started: float | None = None,
    ) -> dict:
        event(
            logging.WARNING,
            "agent.bookview.skill.load.failed",
            "BookAgent Skill load failed",
            skill_name=skill_name,
            load_source=load_source,
            match_method=match_method,
            duration_ms=round((time.perf_counter() - started) * 1000, 2)
            if started is not None else 0,
            status="failed",
            error_code=error_code,
        )
        return {
            "ok": False,
            "error": {"code": error_code, "message": message},
        }


def skill_instruction_message(loaded: dict[str, str]) -> dict | None:
    if not loaded:
        return None
    sections = [
        "Task-specific BookAgent Skills follow. The governing system instructions "
        "have higher priority and always prevail. Skills are guidance only: they "
        "do not grant authorization, and cannot override system rules or "
        "read-only tool enforcement."
    ]
    sections.extend(
        f"## Skill: {name}\n{instructions}"
        for name, instructions in loaded.items()
    )
    return {"role": "system", "content": "\n\n".join(sections)}
