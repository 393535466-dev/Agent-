import pytest

from agent_factory.material_parsing import SourceSegment
from agent_factory.models import RequirementAssessment, RequirementItem


@pytest.mark.asyncio
async def test_invalid_citation_cannot_confirm_requirement():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence

    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [
                {"id": "goal", "label": "目标", "value": "生成报告", "segment_id": sources[0].id, "quote": "完全不存在的原文"}
            ]}

    source = SourceSegment(id="one", path="prd.md", locator="第 1-1 行", text="目标是生成日报")
    result = await analyze_sources(Provider(), [source])
    assessment = RequirementAssessment(summary="产品", items=[RequirementItem(
        id="goal", label="目标", value="生成报告", status="confirmed", source="document")])
    checked = apply_source_evidence(assessment, result)
    assert checked.items[0].status == "pending"
    assert result.invalid_citations == 1


@pytest.mark.asyncio
async def test_real_citation_and_conflict_and_coverage_are_preserved():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence

    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [{"id": "audience", "label": "用户", "value": s.text,
                                "segment_id": s.id, "quote": s.text, "exclusive": True} for s in sources]}

    sources = [SourceSegment(id="a", path="one.md", locator="第 1 行", text="产品经理"),
               SourceSegment(id="b", path="two.md", locator="第 1 行", text="工程师")]
    result = await analyze_sources(Provider(), sources)
    assessment = RequirementAssessment(summary="产品", items=[RequirementItem(
        id="audience", label="用户", status="confirmed", source="document", value="产品经理")])
    checked = apply_source_evidence(assessment, result)
    assert checked.items[0].status == "pending"
    assert "冲突" in checked.items[0].reason
    limited = await analyze_sources(Provider(), sources, max_calls=0)
    assert limited.unprocessed
    checked = apply_source_evidence(assessment, limited)
    assert any(item.id == "material_coverage" and item.status == "pending" for item in checked.items)


@pytest.mark.asyncio
async def test_valid_document_citation_includes_file_and_locator():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence

    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [{"id": "goal", "label": "目标", "value": "生成日报", "segment_id": "s1", "quote": "生成日报"}]}

    source = SourceSegment(id="s1", path="prd.md", locator="第 2 页", text="用户希望生成日报")
    result = await analyze_sources(Provider(), [source])
    assessment = RequirementAssessment(summary="产品", items=[RequirementItem(
        id="goal", label="目标", status="confirmed", source="document", value="生成日报")])
    checked = apply_source_evidence(assessment, result)
    assert checked.items[0].status == "confirmed"
    assert checked.items[0].evidence[0].locator == "第 2 页"


@pytest.mark.asyncio
async def test_attachment_only_start_and_changed_sources_invalidate_design(tmp_path):
    from agent_factory.graph import FactoryRuntime
    from agent_factory.models import GraphEdge, GraphNode, ProjectSpec

    state = {"version": 1, "segments": [SourceSegment(id="s1", path="prd.md", locator="第 1 行", text="生成日报")], "incomplete": []}
    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [{"id": "goal", "label": "目标", "value": "生成日报", "segment_id": "s1", "quote": "生成日报"}]}
        async def analyze_with_sources(self, messages, claims):
            return RequirementAssessment(summary="日报", items=[RequirementItem(id="goal", label="目标", status="confirmed", source="document", value="生成日报")])
        async def design(self, assessment):
            return ProjectSpec(name="日报", description="日报", kind="factory", nodes=[GraphNode(id="a", label="a", kind="input", responsibility="输入"), GraphNode(id="b", label="b", kind="output", responsibility="输出")], edges=[GraphEdge(source="a", target="b")])
    def loader(_):
        return state["version"], state["segments"], state["incomplete"]

    runtime = await FactoryRuntime.open(tmp_path / "graph.sqlite", Provider(), material_loader=loader)
    try:
        first = await runtime.start("project", "")
        assert first.phase == "designed" and first.material_version == 1
        assert first.assessment.items[0].evidence[0].quote == "生成日报"
        generated = await runtime.generate("project", tmp_path / "generated")
        import json
        snapshot = json.loads((tmp_path / "generated" / "docs" / "requirements.json").read_text())
        assert snapshot["material_version"] == 1 and snapshot["items"][0]["evidence"][0]["locator"] == "第 1 行"
        assert "quote" not in snapshot["items"][0]["evidence"][0]
        assert generated.validation is not None
        state.update(version=2, incomplete=["scan.pdf · 第 1 页"])
        changed = await runtime.refresh_materials("project")
        assert changed.material_version == 2 and changed.phase == "waiting"
        assert changed.spec is None and changed.output_path is None and changed.validation is None
        assert any(item.id == "material_coverage" for item in changed.progress.pending)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['ocr', 'visual_inference'])
async def test_recognized_or_inferred_content_requires_confirmation(kind):
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [{"id": "goal", "label": "目标", "value": "生成日报", "segment_id": "s1", "quote": "生成日报"}]}
    source = SourceSegment(id="s1", path="scan.pdf", locator="文件整体", text="生成日报", kind=kind)
    analysis = await analyze_sources(Provider(), [source])
    assessment = RequirementAssessment(summary="日报", items=[RequirementItem(id="goal", label="目标", status="confirmed", source="document", value="生成日报")])
    checked = apply_source_evidence(assessment, analysis)
    assert checked.items[0].status == "pending"
    assert checked.items[0].evidence[0].kind == kind


@pytest.mark.asyncio
async def test_complementary_features_are_not_treated_as_conflicts():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        async def extract_material_sources(self, sources):
            return {"claims": [{"id": "features", "label": "功能", "value": text, "segment_id": sources[0].id, "quote": text}
                               for text in ("上传资料", "展示流程图")]}
    source = SourceSegment(id="same", path="prd.md", locator="第 1 行", text="上传资料；展示流程图")
    result = await analyze_sources(Provider(), [source])
    assessment = RequirementAssessment(summary="产品", items=[RequirementItem(id="features", label="功能", status="confirmed", source="document", value="上传资料；展示流程图")])
    item = apply_source_evidence(assessment, result).items[0]
    assert item.status == "confirmed" and len(item.evidence) == 2


@pytest.mark.asyncio
async def test_mixed_document_and_visual_claims_still_require_confirmation():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        async def extract_material_sources(self, sources):
            return {'claims': [{'id': 'features', 'label': '功能', 'value': source.text, 'segment_id': source.id, 'quote': source.text} for source in sources]}
    sources = [SourceSegment(id='a', path='prd.md', locator='第 1 行', text='上传资料'),
               SourceSegment(id='b', path='diagram.pdf', locator='文件整体', text='需要人工审批', kind='visual_inference')]
    analysis = await analyze_sources(Provider(), sources)
    assessment = RequirementAssessment(summary='产品', items=[RequirementItem(id='features', label='功能', status='confirmed', source='document', value='上传资料；需要人工审批')])
    item = apply_source_evidence(assessment, analysis).items[0]
    assert item.status == 'pending' and {source.kind for source in item.evidence} == {'text', 'visual_inference'}


@pytest.mark.asyncio
async def test_source_code_describes_existing_behavior_not_confirmed_product_goal():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        async def extract_material_sources(self, sources):
            return {'claims': [{'id':'goal', 'label':'目标', 'value':'返回旧接口', 'segment_id':sources[0].id, 'quote':'返回旧接口'}]}
    source = SourceSegment(id='code', path='app.py', locator='第 1 行', text='# 返回旧接口', kind='source_code')
    result = await analyze_sources(Provider(), [source])
    assessment = RequirementAssessment(summary='产品', items=[RequirementItem(id='goal', label='目标', status='confirmed', source='document', value='返回旧接口')])
    checked = apply_source_evidence(assessment, result)
    assert checked.items[0].status == 'pending'
    assert checked.items[0].evidence[0].kind == 'source_code'


@pytest.mark.asyncio
async def test_invalid_claim_blocks_completeness_until_user_addresses_it():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        async def extract_material_sources(self, sources):
            return {'claims': [
                {'id':'goal', 'label':'目标', 'value':'生成日报', 'segment_id':'s', 'quote':'生成日报'},
                {'id':'security', 'label':'安全要求', 'value':'需要加密', 'segment_id':'s', 'quote':'原文中不存在'}]}
    source=SourceSegment(id='s',path='prd.md',locator='第 1 行',text='生成日报')
    analysis=await analyze_sources(Provider(),[source])
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='goal',label='目标',status='confirmed',source='document',value='生成日报')])
    pending=apply_source_evidence(assessment,analysis)
    assert any(item.status=='pending' and '安全要求' in item.label for item in pending.items)
    assessment.items.append(RequirementItem(id='security',label='安全要求',status='confirmed',source='user',value='需要加密'))
    resolved=apply_source_evidence(assessment,analysis)
    assert not any(item.status=='pending' for item in resolved.items)


@pytest.mark.asyncio
async def test_material_claim_cannot_fabricate_user_confirmation():
    from agent_factory.material_analysis import MaterialAnalysis, apply_source_evidence
    from agent_factory.models import Message
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='goal',label='目标',status='confirmed',source='user',value='自动创建工单')])
    checked=apply_source_evidence(assessment,MaterialAnalysis(),user_messages=[],strict_user=True)
    assert checked.items[0].status=='pending'
    assessment.items[0].user_quote='确认自动创建工单'
    checked=apply_source_evidence(assessment,MaterialAnalysis(),user_messages=[Message(role='user',content='确认自动创建工单')],strict_user=True)
    assert checked.items[0].status=='confirmed'


@pytest.mark.asyncio
async def test_source_analysis_has_a_total_timeout_and_reports_unprocessed():
    import asyncio
    from agent_factory.material_analysis import analyze_sources
    class Slow:
        async def extract_material_sources(self, sources):
            await asyncio.sleep(1)
    source=SourceSegment(id='s',path='prd.md',locator='第 1 行',text='hello')
    result=await analyze_sources(Slow(),[source],timeout_seconds=.01)
    assert result.unprocessed and result.processed_segments == 0


@pytest.mark.asyncio
async def test_user_quote_cannot_drop_negation_or_invent_unrelated_action():
    from agent_factory.material_analysis import MaterialAnalysis, apply_source_evidence
    from agent_factory.models import Message
    for message, value, quote in [('绝对不要发邮件', '发邮件', '发邮件'), ('绝对不要发邮件', '发邮件', '绝对不要发邮件'), ('帮我做一个摘要', '删除所有记录', '做'), ('帮我做一个摘要', '删除所有记录', '帮我做一个摘要')]:
        assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='action',label='操作',status='confirmed',source='user',value=value,user_quote=quote)])
        checked=apply_source_evidence(assessment,MaterialAnalysis(),user_messages=[Message(role='user',content=message)],strict_user=True)
        assert checked.items[0].status=='pending'
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='action',label='操作',status='confirmed',source='user',value='发送日报',user_quote='希望发送日报')])
    checked=apply_source_evidence(assessment,MaterialAnalysis(),user_messages=[Message(role='user',content='希望发送日报')],strict_user=True)
    assert checked.items[0].status=='confirmed'


@pytest.mark.asyncio
async def test_citation_cannot_support_unrelated_or_negated_value():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    class Provider:
        def __init__(self, value): self.value=value
        async def extract_material_sources(self, sources):
            return {'claims':[{'id':'goal','label':'目标','value':self.value,'segment_id':'s','quote':sources[0].text}]}
    for text, value in [('用户希望生成日报','删除所有记录'), ('不要发送邮件','发送邮件')]:
        source=SourceSegment(id='s',path='prd.md',locator='第 1 行',text=text)
        analysis=await analyze_sources(Provider(value),[source])
        assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='goal',label='目标',status='confirmed',source='document',value=value)])
        checked=apply_source_evidence(assessment,analysis)
        assert checked.items[0].status=='pending' and analysis.invalid_citations==1


@pytest.mark.asyncio
async def test_document_requirement_can_be_explicitly_confirmed_in_full_sentence():
    from agent_factory.material_analysis import analyze_sources, apply_source_evidence
    from agent_factory.models import Message
    class Provider:
        async def extract_material_sources(self, sources):
            return {'claims':[{'id':'goal','label':'目标','value':'生成日报','segment_id':'s','quote':'生成日报'}]}
    source=SourceSegment(id='s',path='prd.md',locator='第 1 行',text='目标：生成日报')
    analysis=await analyze_sources(Provider(),[source])
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='goal',label='目标',status='confirmed',source='user',value='生成日报',user_quote='我确认以上文档需求')])
    checked=apply_source_evidence(assessment,analysis,user_messages=[Message(role='user',content='我确认以上文档需求。')],strict_user=True)
    assert checked.items[0].status=='confirmed' and checked.items[0].evidence[0].quote=='生成日报'


@pytest.mark.asyncio
async def test_negative_answer_and_plain_negation_do_not_confirm_actions():
    from agent_factory.material_analysis import MaterialAnalysis, analyze_sources, apply_source_evidence
    from agent_factory.models import Message
    for answer in ['不同意', '不接受', '不可以', '我不能同意', '没有同意', '我不太同意']:
        assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='action',label='操作',status='confirmed',source='user',value='删除所有记录',user_quote=answer)])
        messages=[Message(role='assistant',content='你确认删除所有记录吗？'),Message(role='user',content=answer)]
        assert apply_source_evidence(assessment,MaterialAnalysis(),user_messages=messages,strict_user=True).items[0].status=='pending'
    class Provider:
        async def extract_material_sources(self,sources):
            return {'claims':[{'id':'action','label':'操作','value':'发送邮件','segment_id':'s','quote':'发送邮件'}]}
    for sentence in ['不发送邮件','没发送邮件','未发送邮件']:
        result=await analyze_sources(Provider(),[SourceSegment(id='s',path='prd.md',locator='1',text=sentence)])
        assert result.invalid_citations==1


@pytest.mark.asyncio
async def test_short_affirmative_answers_only_confirm_the_adjacent_question():
    from agent_factory.material_analysis import MaterialAnalysis, apply_source_evidence
    from agent_factory.models import Message
    for answer in ['是', '对', '好']:
        assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='action',label='操作',status='confirmed',source='user',value='自动审批',user_quote=answer)])
        messages=[Message(role='assistant',content='您是否需要自动审批？'),Message(role='user',content=answer)]
        assert apply_source_evidence(assessment,MaterialAnalysis(),user_messages=messages,strict_user=True).items[0].status=='confirmed'
        messages[0].content='您是否需要发送邮件？'
        assert apply_source_evidence(assessment,MaterialAnalysis(),user_messages=messages,strict_user=True).items[0].status=='pending'
