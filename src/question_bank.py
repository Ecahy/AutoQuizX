"""
Question bank loader and matcher for pre-seeded exam data.
Parses all XLSX files under the configured directory and provides
lightweight fuzzy matching so OCR results can reuse known answers.
"""
import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Set
from zipfile import ZipFile
import xml.etree.ElementTree as ET

try:
    from rapidfuzz import fuzz as rapid_fuzz
    RAPIDFUZZ_AVAILABLE = True
except ImportError:
    rapid_fuzz = None
    RAPIDFUZZ_AVAILABLE = False

logger = logging.getLogger(__name__)

EXCEL_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

QUESTION_HEADERS = [
    "题干",
    "题目",
    "题目内容",
    "题目（必填）",
    "题目名称",
    "问题",
]

ANSWER_HEADERS = [
    "正确答案",
    "答案",
    "参考答案",
    "标准答案",
    "答案（必填）",
]

EXPLANATION_HEADERS = [
    "解析",
    "答案解析",
    "答案解析（选填）",
    "解析说明",
    "解释",
]

OPTION_ALIASES: Dict[str, List[str]] = {
    "A": ["A", "选项A", "A选项", "A．", "A.", "A、", "A)"],
    "B": ["B", "选项B", "B选项", "B．", "B.", "B、", "B)"],
    "C": ["C", "选项C", "C选项", "C．", "C.", "C、", "C)"],
    "D": ["D", "选项D", "D选项", "D．", "D.", "D、", "D)"],
}

OPTION_SPLIT_HINTS = [
    "\nA.",
    "\nA．",
    "\nA、",
    "\nA:",
    "\nA：",
    "\nA)",
    "\nA）",
    " A.",
    " A．",
    " A、",
    " A:",
    " A：",
    " A)",
    " A）",
]
OPTION_LINE_PATTERN = re.compile(r"(?m)^\s*[A-D][\.\．、:：）)]?")
OPTION_LINE_WITH_TEXT = re.compile(r"(?m)^\s*([A-D])[\.\．、:：）)]?\s*(.+)$")
OPTION_VALUE_PREFIX = re.compile(r"^\s*[A-D][\.\．、:：）)]?\s*")

OPTION_PREFIXES = [
    "单选题",
    "多选题",
    "判断题",
    "填空题",
    "选择题",
]


def _normalize_key(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def _column_index(column: str) -> int:
    index = 0
    for char in column:
        if char.isalpha():
            index = index * 26 + (ord(char.upper()) - 64)
    return index


def _normalize_question_text(text: str) -> str:
    if not text:
        return ""
    normalized = text.strip()
    normalized = _strip_leading_labels(normalized)
    normalized = _strip_leading_numbering(normalized)
    normalized = normalized.replace("（", "(").replace("）", ")")
    normalized = normalized.replace("“", "\"").replace("”", "\"")
    normalized = normalized.lower()
    normalized = re.sub(r"\s+", "", normalized)
    normalized = re.sub(r"[，。！？、,.!?；;:\"'《》<>【】\\-]", "", normalized)
    return normalized


def _clean_answer_text(answer: str) -> str:
    if not answer:
        return ""
    return "".join(ch for ch in answer.upper() if ch in "ABCD")


def _extract_question_part(raw_text: str) -> str:
    if not raw_text:
        return ""
    text = raw_text.replace("\r", "\n")
    cutoff = len(text)
    for marker in OPTION_SPLIT_HINTS:
        pos = text.find(marker)
        if pos != -1 and pos < cutoff:
            cutoff = pos
    option_match = OPTION_LINE_PATTERN.search(text)
    if option_match:
        cutoff = min(cutoff, option_match.start())
    question = text[:cutoff].strip() or text.strip()
    return _strip_leading_numbering(_strip_leading_labels(question))


def _extract_option_texts(raw_text: str) -> Dict[str, str]:
    options: Dict[str, str] = {}
    for match in OPTION_LINE_WITH_TEXT.finditer(raw_text):
        letter = match.group(1).upper()
        value = match.group(2).strip()
        if value:
            options[letter] = value
    return options


def _strip_leading_numbering(text: str) -> str:
    if not text:
        return ""
    pattern = r"^(?:第?\s*\d+\s*[题题目]?|[0-9]+|[(（]\d+[)）])(?:[\.．、:：\s-]+)?"
    return re.sub(pattern, "", text, count=1)


def _strip_leading_labels(text: str) -> str:
    if not text:
        return ""
    cleaned = text
    changed = True
    while True:
        changed = False
        stripped = cleaned.lstrip()
        if stripped != cleaned:
            cleaned = stripped
            changed = True

        for label in OPTION_PREFIXES:
            if cleaned.startswith(label):
                cleaned = cleaned[len(label):]
                cleaned = cleaned.lstrip(" ：:/\\-")
                changed = True
                break

        if not changed:
            new_cleaned = re.sub(r"^\d+\s*/\s*\d+\s*", "", cleaned)
            if new_cleaned != cleaned:
                cleaned = new_cleaned
                changed = True

        if not changed:
            break
    return cleaned


def _normalize_option_text(text: str) -> str:
    if not text:
        return ""
    normalized = OPTION_VALUE_PREFIX.sub("", text).lower()
    normalized = re.sub(r"\s+", "", normalized)
    normalized = normalized.replace("（", "(").replace("）", ")")
    return normalized


def _ngram_jaccard(a: str, b: str, n: int = 2) -> float:
    set_a = _generate_ngrams(a, n)
    set_b = _generate_ngrams(b, n)
    if not set_a or not set_b:
        return 0.0
    intersection = len(set_a & set_b)
    union = len(set_a | set_b)
    if union == 0:
        return 0.0
    return intersection / union


def _compute_similarity(text_a: str, text_b: str) -> float:
    if not text_a or not text_b:
        return 0.0
    if RAPIDFUZZ_AVAILABLE and rapid_fuzz:
        scores = [
            rapid_fuzz.token_set_ratio(text_a, text_b) / 100.0,
            rapid_fuzz.token_sort_ratio(text_a, text_b) / 100.0,
            rapid_fuzz.partial_ratio(text_a, text_b) / 100.0,
            rapid_fuzz.ratio(text_a, text_b) / 100.0,
        ]
        return max(scores)

    return max(
        SequenceMatcher(None, text_a, text_b).ratio(),
        _longest_common_substring_ratio(text_a, text_b),
        _ngram_jaccard(text_a, text_b, 2)
    )


def _option_similarity(text_a: str, text_b: str) -> float:
    if not text_a or not text_b:
        return 0.0
    if RAPIDFUZZ_AVAILABLE and rapid_fuzz:
        return rapid_fuzz.ratio(text_a, text_b) / 100.0
    return max(
        SequenceMatcher(None, text_a, text_b).ratio(),
        _ngram_jaccard(text_a, text_b, 2)
    )


def _read_shared_strings(zf: ZipFile) -> Dict[int, str]:
    path = "xl/sharedStrings.xml"
    if path not in zf.namelist():
        return {}
    root = ET.fromstring(zf.read(path))
    shared = {}
    for idx, si in enumerate(root.findall(f"{EXCEL_NS}si")):
        text = "".join(node.text or "" for node in si.iter(f"{EXCEL_NS}t"))
        shared[idx] = text
    return shared


def _parse_cell_value(cell, shared_strings: Dict[int, str]) -> str:
    cell_type = cell.get("t")
    if cell_type == "s":
        value_node = cell.find(f"{EXCEL_NS}v")
        if value_node is None or value_node.text is None:
            return ""
        return shared_strings.get(int(value_node.text), "")
    if cell_type == "inlineStr":
        is_node = cell.find(f"{EXCEL_NS}is")
        if is_node is None:
            return ""
        return "".join(node.text or "" for node in is_node.iter(f"{EXCEL_NS}t"))
    value_node = cell.find(f"{EXCEL_NS}v")
    return value_node.text if value_node is not None else ""


def _iter_sheet_rows(zf: ZipFile, sheet_path: str, shared_strings: Dict[int, str]):
    root = ET.fromstring(zf.read(sheet_path))
    for row in root.findall(f".//{EXCEL_NS}row"):
        cells: Dict[str, str] = {}
        for cell in row.findall(f"{EXCEL_NS}c"):
            ref = cell.get("r", "")
            column = "".join(ch for ch in ref if ch.isalpha())
            cells[column] = _parse_cell_value(cell, shared_strings).strip()
        if cells:
            ordered = dict(sorted(cells.items(), key=lambda item: _column_index(item[0])))
            yield ordered


def _looks_like_header(row: Dict[str, str]) -> bool:
    headers = [value.strip() for value in row.values() if value.strip()]
    if not headers:
        return False
    question_keys = {_normalize_key(item) for item in QUESTION_HEADERS}
    answer_keys = {_normalize_key(item) for item in ANSWER_HEADERS}
    explanation_keys = {_normalize_key(item) for item in EXPLANATION_HEADERS}
    option_keys = {
        _normalize_key(alias)
        for aliases in OPTION_ALIASES.values()
        for alias in aliases
    }
    normalized_values = {_normalize_key(header) for header in headers}

    has_question = any(value in question_keys for value in normalized_values)
    has_answer = any(value in answer_keys for value in normalized_values)
    has_explanation = any(value in explanation_keys for value in normalized_values)
    option_count = len(normalized_values.intersection(option_keys))

    return (has_question or has_explanation) and has_answer and option_count >= 2


def _get_value(row: Dict[str, str], aliases: List[str]) -> str:
    simplified = {_normalize_key(key): value for key, value in row.items()}
    for alias in aliases:
        alias_key = _normalize_key(alias)
        if alias_key in simplified:
            value = simplified[alias_key]
            if value:
                return value.strip()
    return ""


def _generate_trigrams(text: str) -> Set[str]:
    if not text:
        return set()
    if len(text) <= 3:
        return {text}
    return {text[i:i + 3] for i in range(len(text) - 2)}


def _generate_ngrams(text: str, n: int) -> Set[str]:
    if not text or n <= 0:
        return set()
    if len(text) <= n:
        return {text}
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def _longest_common_substring_ratio(text_a: str, text_b: str) -> float:
    if not text_a or not text_b:
        return 0.0
    matcher = SequenceMatcher(None, text_a, text_b)
    match = matcher.find_longest_match(0, len(text_a), 0, len(text_b))
    if match.size == 0:
        return 0.0
    shorter_length = min(len(text_a), len(text_b))
    if shorter_length == 0:
        return 0.0
    return match.size / shorter_length


@dataclass
class QuestionEntry:
    question: str
    normalized_question: str
    options: List[Tuple[str, str]]
    answer: str
    explanation: str
    source: str


class QuestionBank:
    """Loads XLSX question banks and performs fuzzy matching."""

    def __init__(
        self,
        directory: str,
        min_similarity: float = 0.78,
        custom_store: Optional[str] = None,
        allow_updates: bool = True,
    ):
        self.directory = Path(directory)
        self.min_similarity = min_similarity
        self.entries: List[QuestionEntry] = []
        self.entry_keys: Set[str] = set()
        self.exact_index: Dict[str, List[int]] = defaultdict(list)
        self.trigram_index: Dict[str, Set[int]] = defaultdict(set)
        self.custom_store_path = Path(custom_store) if custom_store else None
        self.allow_updates = allow_updates and self.custom_store_path is not None
        self.custom_payloads: List[Dict] = []

        if not self.directory.exists():
            logger.warning("题库目录不存在: %s", self.directory)

        self._load_directory()
        self._load_custom_store()
        if not RAPIDFUZZ_AVAILABLE:
            logger.warning("rapidfuzz 未安装, 使用回退匹配算法。建议: pip install rapidfuzz")
        self._build_indexes()
        logger.info("题库预热完成 - 共加载 %d 道题", len(self.entries))

    def __len__(self) -> int:
        return len(self.entries)

    def _load_directory(self):
        files = sorted(self.directory.glob("*.xlsx"))
        if not files:
            logger.warning("题库目录内没有找到 xlsx 文件: %s", self.directory)
            return

        for file_path in files:
            loaded = self._load_file(file_path)
            logger.info("加载题库 %s → %d 题", file_path.name, loaded)

    def _load_file(self, file_path: Path) -> int:
        count = 0
        try:
            with ZipFile(file_path) as zf:
                shared_strings = _read_shared_strings(zf)
                sheet_paths = [
                    name for name in zf.namelist()
                    if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
                ]
                sheet_paths.sort()

                for sheet_path in sheet_paths:
                    header_row: Optional[Dict[str, str]] = None
                    for row in _iter_sheet_rows(zf, sheet_path, shared_strings):
                        if _looks_like_header(row):
                            header_row = row
                            continue

                        if not header_row:
                            continue

                        normalized_row = {
                            header_row.get(column, "").strip(): value
                            for column, value in row.items()
                        }
                        normalized_row = {key: value for key, value in normalized_row.items() if key}
                        if not normalized_row:
                            continue

                        entry = self._row_to_entry(normalized_row, file_path.name)
                        if entry:
                            self._register_entry(entry)
                            count += 1
        except Exception as exc:
            logger.error("读取题库 %s 失败: %s", file_path, exc)
        return count

    def _load_custom_store(self):
        if not self.custom_store_path or not self.custom_store_path.exists():
            return
        try:
            with open(self.custom_store_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            logger.error("读取自定义题库失败: %s", exc)
            return

        if not isinstance(data, list):
            logger.warning("自定义题库格式异常, 期望列表: %s", self.custom_store_path)
            return

        loaded = 0
        for payload in data:
            entry = self._payload_to_entry(payload)
            if entry:
                self._register_entry(entry)
                clean_payload = {
                    "question": entry.question,
                    "options": [text for _, text in entry.options],
                    "answer": entry.answer,
                    "explanation": entry.explanation,
                    "source": payload.get("source", "custom"),
                }
                self.custom_payloads.append(clean_payload)
                loaded += 1
        logger.info("加载自定义题库 %s → %d 题", self.custom_store_path, loaded)

    def _build_indexes(self):
        self.exact_index.clear()
        self.trigram_index.clear()
        for idx, entry in enumerate(self.entries):
            self._index_entry(idx, entry)

    def _index_entry(self, idx: int, entry: QuestionEntry):
        self.exact_index[entry.normalized_question].append(idx)
        for trigram in _generate_trigrams(entry.normalized_question):
            self.trigram_index[trigram].add(idx)

    def _candidate_indices(self, normalized_query: str) -> Set[int]:
        trigrams = _generate_trigrams(normalized_query)
        candidates: Set[int] = set()
        for trigram in trigrams:
            indices = self.trigram_index.get(trigram)
            if indices:
                candidates.update(indices)
        if not candidates:
            return set(range(len(self.entries)))
        return candidates

    def _row_to_entry(self, row: Dict[str, str], source: str) -> Optional[QuestionEntry]:
        question = _get_value(row, QUESTION_HEADERS)
        answer_text = _get_value(row, ANSWER_HEADERS)
        if not question or not answer_text:
            return None

        answer = _clean_answer_text(answer_text)
        if not answer:
            return None

        options: List[Tuple[str, str]] = []
        for letter in ["A", "B", "C", "D"]:
            value = _get_value(row, OPTION_ALIASES.get(letter, []))
            if value:
                options.append((letter, value))

        explanation = _get_value(row, EXPLANATION_HEADERS)
        normalized_question = _normalize_question_text(question)

        return QuestionEntry(
            question=question.strip(),
            normalized_question=normalized_question,
            options=options,
            answer=answer,
            explanation=explanation,
            source=source,
        )

    def _payload_to_entry(self, payload: Dict) -> Optional[QuestionEntry]:
        try:
            question = payload.get("question", "").strip()
            options = payload.get("options", [])
            answer = payload.get("answer", "")
            explanation = payload.get("explanation", "")
            source = payload.get("source", "custom")
        except AttributeError:
            return None

        if not question or not options or not answer:
            return None

        formatted_options: List[Tuple[str, str]] = []
        for idx, option_text in enumerate(options):
            if not option_text:
                continue
            clean_text = OPTION_VALUE_PREFIX.sub("", str(option_text)).strip()
            if not clean_text:
                continue
            letter = chr(65 + idx)
            formatted_options.append((letter, clean_text))

        entry = QuestionEntry(
            question=question,
            normalized_question=_normalize_question_text(question),
            options=formatted_options,
            answer=_clean_answer_text(answer),
            explanation=str(explanation or ""),
            source=source,
        )
        return entry

    def _register_entry(self, entry: QuestionEntry):
        key = self._entry_key(entry)
        if key in self.entry_keys:
            return
        self.entries.append(entry)
        self.entry_keys.add(key)

    def _entry_key(self, entry: QuestionEntry) -> str:
        option_texts = "|".join(text.strip() for _, text in entry.options)
        return f"{entry.normalized_question}|{option_texts}"

    def find_best_match(self, raw_text: str) -> Optional[Tuple[QuestionEntry, float, Dict[str, str], Dict[str, str]]]:
        if not self.entries:
            return None
        ocr_options = _extract_option_texts(raw_text)
        question_part = _extract_question_part(raw_text)
        normalized_query = _normalize_question_text(question_part)
        if not normalized_query:
            return None

        exact_list = self.exact_index.get(normalized_query)
        if exact_list:
            entry = self.entries[exact_list[0]]
            mapping = self._align_options(entry, ocr_options)
            return entry, 1.0, mapping, ocr_options

        best_entry: Optional[QuestionEntry] = None
        best_score = 0.0
        for idx in self._candidate_indices(normalized_query):
            entry = self.entries[idx]
            combined_score = _compute_similarity(normalized_query, entry.normalized_question)
            if combined_score > best_score:
                best_entry = entry
                best_score = combined_score

        if best_entry and best_score >= self.min_similarity:
            mapping = self._align_options(best_entry, ocr_options)
            return best_entry, best_score, mapping, ocr_options

        if best_entry and best_score >= max(self.min_similarity - 0.2, 0.55):
            overlap = self._option_overlap(best_entry, ocr_options)
            if overlap >= 2:
                mapping = self._align_options(best_entry, ocr_options)
                return best_entry, best_score, mapping, ocr_options

        return None

    def add_entry_from_result(self, result: Dict) -> bool:
        if not self.allow_updates or not self.custom_store_path:
            return False

        question = (result.get("question") or "").strip()
        options = result.get("options") or []
        answer = (result.get("answer") or "").strip()
        explanation = result.get("explanation", "")
        if not question or not options or not answer:
            return False

        clean_options = []
        for option_text in options:
            text = OPTION_VALUE_PREFIX.sub("", str(option_text)).strip()
            if text:
                clean_options.append(text)

        payload = {
            "question": question,
            "options": clean_options,
            "answer": answer,
            "explanation": explanation,
            "source": "custom",
        }

        entry = self._payload_to_entry(payload)
        if not entry:
            return False

        key = self._entry_key(entry)
        if key in self.entry_keys:
            return False

        self.entries.append(entry)
        self.entry_keys.add(key)
        self.custom_payloads.append(payload)
        self._index_entry(len(self.entries) - 1, entry)
        self._write_custom_store()
        logger.info("自定义题库新增: %s", entry.question[:40])
        return True

    def _write_custom_store(self):
        if not self.custom_store_path:
            return
        try:
            self.custom_store_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.custom_store_path, "w", encoding="utf-8") as fh:
                json.dump(self.custom_payloads, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.error("写入自定义题库失败: %s", exc)

    def _option_overlap(self, entry: QuestionEntry, ocr_options: Dict[str, str]) -> int:
        if not ocr_options:
            return 0
        count = 0
        for letter, option_text in entry.options:
            ocr_text = ocr_options.get(letter)
            if not ocr_text:
                continue
            entry_norm = _normalize_option_text(option_text)
            ocr_norm = _normalize_option_text(ocr_text)
            if not entry_norm or not ocr_norm:
                continue
            if _option_similarity(entry_norm, ocr_norm) >= 0.8:
                count += 1
        return count

    def _align_options(self, entry: QuestionEntry, ocr_options: Dict[str, str]) -> Dict[str, str]:
        if not ocr_options:
            return {}
        mapping: Dict[str, str] = {}
        used: Set[str] = set()
        normalized_ocr = {
            letter.upper(): _normalize_option_text(text)
            for letter, text in ocr_options.items()
        }
        for letter, option_text in entry.options:
            entry_norm = _normalize_option_text(option_text)
            if not entry_norm:
                continue
            best_letter = None
            best_score = 0.0
            for ocr_letter, ocr_norm in normalized_ocr.items():
                if not ocr_norm or ocr_letter in used:
                    continue
                score = _option_similarity(entry_norm, ocr_norm)
                if score > best_score:
                    best_letter = ocr_letter
                    best_score = score
            if best_letter and best_score >= 0.7:
                mapping[letter] = best_letter
                used.add(best_letter)
        return mapping

    @staticmethod
    def build_result(entry: QuestionEntry) -> Dict:
        """Convert a question entry into recognizer result format."""
        return {
            "question": entry.question,
            "options": [option_text for _, option_text in entry.options],
            "answer": entry.answer,
            "explanation": entry.explanation,
            "is_multiple": len(entry.answer) > 1,
            "from_question_bank": True,
            "source": entry.source,
        }
