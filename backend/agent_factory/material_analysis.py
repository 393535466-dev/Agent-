"""Extract bounded, verifiable claims from untrusted material segments."""
from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field

from agent_factory.material_parsing import SourceSegment
from agent_factory.models import EvidenceReference, Message, RequirementAssessment, RequirementItem


class SourceClaim(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=2000)
    segment_id: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=500)
    exclusive: bool = False


class SourceExtraction(BaseModel):
    claims: list[SourceClaim] = Field(default_factory=list, max_length=100)


class VerifiedClaim(SourceClaim):
    evidence: EvidenceReference


class InvalidClaim(BaseModel):
    id: str
    label: str


class MaterialAnalysis(BaseModel):
    claims: list[VerifiedClaim] = Field(default_factory=list)
    unprocessed: list[str] = Field(default_factory=list)
    invalid_citations: int = 0
    invalid_claims: list[InvalidClaim] = Field(default_factory=list)
    processed_segments: int = 0
    total_segments: int = 0


NEGATION = re.compile(r'(?:不要|不许|禁止|不得|不能|不可|不允许|绝不|无需|避免|未获授权|不|没|未|无).{0,15}$')
NEGATIVE_RESPONSE = re.compile(r'(?:不|没|未|无|拒绝|非).{0,12}(?:同意|接受|可以|确认|授权|认可|行|需要)|拒绝|否定|不行')
SENTENCE_END = re.compile(r'[。！？!?；;\n]')


def _literal_supported(value: str, quote: str, source_text: str) -> bool:
    value, quote = value.strip(), quote.strip()
    quote_start = source_text.find(quote)
    offset = quote.find(value)
    if not value or not quote or quote_start < 0 or offset < 0:
        return False
    position = quote_start + offset
    prefix = re.split(r'[。！？!?；;，,\n]', source_text[:position])[-1]
    return not (NEGATION.search(prefix) and not re.search(r'不要|不许|禁止|不得|不能|不可|不允许|绝不|无需|避免|不|没|未|无', value))


def _matches_claim_values(value: str, claims: list[VerifiedClaim]) -> bool:
    remaining = value or ''
    found = False
    for claim in sorted(claims, key=lambda candidate: len(candidate.value), reverse=True):
        if claim.value in remaining:
            remaining = remaining.replace(claim.value, '', 1)
            found = True
    return found and not remaining.strip(' \t\r\n，,；;。.!！、/|')


def _user_grounded(item: RequirementItem, messages: list[Message], claims: list[VerifiedClaim]) -> bool:
    quote = item.user_quote.strip().strip('。！？!?；; \t\n')
    if not quote:
        return False
    for index, message in enumerate(messages):
        if message.role != 'user':
            continue
        full = message.content.strip().strip('。！？!?；; \t\n')
        sentences = [part.strip().strip('。！？!?；; \t\n') for part in SENTENCE_END.split(message.content)]
        if quote != full and quote not in sentences:
            continue
        value = (item.value or '').strip()
        if value and _literal_supported(value, value, quote):
            return True
        affirmative = not NEGATIVE_RESPONSE.search(quote) and (quote in {'是', '对', '好', '好的', '是的', '对的', '可以', '同意', '没问题'} or bool(re.match(r'^(?:我|我们)?(?:确认|同意|接受|采用|授权)', quote)) or bool(re.search(r'(?:我|我们)(?:确认|同意|接受|采用|授权)', quote)))
        document_reference = bool(re.search(r'文档|资料|上述|以上|全部|所有', quote))
        if affirmative and document_reference and _matches_claim_values(value, claims):
            return True
        if affirmative and value and index and messages[index - 1].role == 'assistant' and _literal_supported(value, value, messages[index - 1].content):
            return True
        if (item.source == 'user_authorized' and re.search(r'授权|由你决定|自行决定', quote)
                and re.search(r'默认|未指定|细节', value) and not re.search(r'删除|写入|发送|支付|发布', value)):
            return True
    return False


async def analyze_sources(provider: Any, segments: list[SourceSegment], *, max_calls: int = 12,
                          incomplete: list[str] | None = None, timeout_seconds: float = 120) -> MaterialAnalysis:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    result = MaterialAnalysis(total_segments=len(segments), unprocessed=list(incomplete or []))
    batches: list[list[SourceSegment]] = []
    current: list[SourceSegment] = []
    size = 0
    for segment in segments:
        if current and (size + len(segment.text) > 8000 or len(current) >= 20):
            batches.append(current)
            current, size = [], 0
        current.append(segment)
        size += len(segment.text)
    if current:
        batches.append(current)
    for index, batch in enumerate(batches):
        if index >= max_calls:
            result.unprocessed.extend(f'{item.filename or item.path} · {item.locator}' for item in batch)
            continue
        if not hasattr(provider, 'extract_material_sources'):
            result.unprocessed.extend(f'{item.filename or item.path} · {item.locator}' for item in batch)
            continue
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            result.unprocessed.extend(f'{item.filename or item.path} · {item.locator}' for item in batch)
            continue
        try:
            extraction = SourceExtraction.model_validate(await asyncio.wait_for(provider.extract_material_sources(batch), timeout=remaining))
        except TimeoutError:
            result.unprocessed.extend(f'{item.filename or item.path} · {item.locator}' for item in batch)
            continue
        lookup = {item.id: item for item in batch}
        for claim in extraction.claims:
            source = lookup.get(claim.segment_id)
            if source is None or not _literal_supported(claim.value, claim.quote, source.text):
                result.invalid_citations += 1
                result.invalid_claims.append(InvalidClaim(id=claim.id, label=claim.label))
                continue
            reference = EvidenceReference(material_id=source.material_id, segment_id=source.id, filename=source.filename or source.path,
                                          path=source.path, locator=source.locator, quote=claim.quote, kind=source.kind)
            result.claims.append(VerifiedClaim(**claim.model_dump(), evidence=reference))
        result.processed_segments += len(batch)
    return result


def apply_source_evidence(assessment: RequirementAssessment, analysis: MaterialAnalysis, *,
                          user_messages: list[Message] | None = None, strict_user: bool = False) -> RequirementAssessment:
    by_id: dict[str, list[VerifiedClaim]] = defaultdict(list)
    for claim in analysis.claims:
        by_id[claim.id].append(claim)
    items: list[RequirementItem] = []
    for original in assessment.items:
        item = original.model_copy(deep=True)
        if item.source == 'document':
            claims = by_id.get(item.id, [])
            exclusive_values = {' '.join(claim.value.split()).casefold() for claim in claims if claim.exclusive}
            remaining = item.value or ''
            matched = []
            for claim in sorted(claims, key=lambda value: len(value.value), reverse=True):
                if claim.value in remaining:
                    remaining = remaining.replace(claim.value, '', 1)
                    matched.append(claim)
            # Aggregated requirements may join several exact claims with punctuation only.
            remaining = remaining.strip(' \t\r\n，,；;。.!！、/|')
            if len(exclusive_values) > 1:
                item.status, item.reason = 'pending', '资料中互斥的描述存在冲突，请确认。'
                item.evidence = [claim.evidence for claim in claims[:5]]
            elif not matched or remaining:
                item.status, item.reason, item.evidence = 'pending', '资料中没有可核实的原文依据，请确认。', []
            else:
                item.evidence = [claim.evidence for claim in matched[:5]]
                if any(claim.evidence.kind in {'ocr', 'visual_inference', 'source_code'} for claim in matched):
                    item.status, item.reason = 'pending', '该内容来自源码现状、在线识别或图像推断，请确认是否作为目标需求。'
        else:
            # A user confirmation must be grounded in an actual user message, not a document.
            item.evidence = []
            if strict_user and item.status in {'confirmed', 'accepted'} and item.source in {'user', 'user_accepted', 'user_authorized'}:
                claims = by_id.get(item.id, [])
                if not _user_grounded(item, user_messages or [], claims):
                    item.status, item.reason = 'pending', '用户原话不足以核实该项，或可能包含否定，请核对。'
                elif item.value and _matches_claim_values(item.value, claims):
                    item.evidence = [claim.evidence for claim in claims if claim.value in item.value][:5]
        items.append(item)
    for claim in analysis.invalid_claims:
        resolved = any(item.status in {'confirmed', 'accepted'} and item.source in {'user', 'user_accepted', 'user_authorized'}
                       and (item.id == claim.id or item.label == claim.label) for item in items)
        existing = any(item.id == 'unverified_' + claim.id for item in items)
        if not resolved and not existing:
            items.append(RequirementItem(id='unverified_' + claim.id, label=claim.label, status='pending', source='agent',
                                         reason='模型引用无法在资料中核实，请核对并补充。'))
    if analysis.unprocessed:
        items = [item for item in items if item.id != 'material_coverage']
        items.append(RequirementItem(id='material_coverage', label='资料分析覆盖', status='pending',
                                     source='agent', value=None, reason='存在未处理的资料内容，请移除或缩小范围。'))
    return assessment.model_copy(update={'items': items})
