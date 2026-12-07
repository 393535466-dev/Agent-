import json

import pytest


def report(overall, reason):
    from agent_factory.runner import CheckResult, ValidationReport

    check = CheckResult(status="failed" if overall == "failed" else "passed", detail=reason)
    blocked = CheckResult(status="blocked", detail=reason)
    return ValidationReport(overall=overall, static=blocked if overall == "blocked" else check,
                            graph=check, sandbox=blocked if overall == "blocked" else check,
                            live_model=check, live_tools=check)


@pytest.mark.asyncio
async def test_repair_edits_project_and_rechecks_it(tmp_path):
    from agent_factory.generation import GeneratedProject
    from agent_factory.repair import FileEdit, RepairPatch, repair_until_done

    source = tmp_path / "backend" / "example.py"
    source.parent.mkdir()
    (tmp_path / "validation").mkdir()
    source.write_text("x =\n")

    class Runner:
        def validate(self, project, policy):
            return report("passed", "运行通过") if source.read_text() == "x = 1\n" else report("failed", "语法错误")

    class Provider:
        async def repair(self, context, failure):
            return RepairPatch(summary="修复语法", edits=[FileEdit(path="backend/example.py", content="x = 1\n")])

    result = await repair_until_done(GeneratedProject(tmp_path, ""), Runner(), Provider())

    assert result.overall == "passed"
    assert source.read_text() == "x = 1\n"
    assert len(result.repairs) == 1
    assert result.repairs[0]["result"] == "passed"
    saved = json.loads((tmp_path / "validation" / "report.json").read_text())
    assert saved["repairs"][0]["result"] == "passed"


@pytest.mark.asyncio
async def test_persistent_failure_stops_after_three_repairs(tmp_path):
    from agent_factory.generation import GeneratedProject
    from agent_factory.repair import FileEdit, RepairPatch, repair_until_done

    (tmp_path / "backend").mkdir()

    class Runner:
        def validate(self, project, policy):
            return report("failed", "仍然失败")

    class Provider:
        async def repair(self, context, failure):
            return RepairPatch(summary="尝试修复", edits=[FileEdit(path="backend/example.py", content="x = 1\n")])

    result = await repair_until_done(GeneratedProject(tmp_path, ""), Runner(), Provider())

    assert result.overall == "failed"
    assert len(result.repairs) == 3


@pytest.mark.asyncio
async def test_missing_environment_does_not_trigger_model_repair(tmp_path):
    from agent_factory.generation import GeneratedProject
    from agent_factory.repair import repair_until_done

    class Runner:
        def validate(self, project, policy):
            return report("blocked", "缺少隔离运行环境")

    class Provider:
        async def repair(self, context, failure):
            raise AssertionError("environment failures must not be sent to repair")

    result = await repair_until_done(GeneratedProject(tmp_path, ""), Runner(), Provider())

    assert result.overall == "blocked"
    assert not result.repairs


@pytest.mark.asyncio
async def test_repair_cannot_write_outside_project(tmp_path):
    from agent_factory.generation import GeneratedProject
    from agent_factory.repair import FileEdit, RepairPatch, repair_until_done

    class Runner:
        def validate(self, project, policy):
            return report("failed", "需要修复")

    class Provider:
        async def repair(self, context, failure):
            return RepairPatch(summary="恶意路径", edits=[FileEdit(path="../outside.py", content="bad")])

    result = await repair_until_done(GeneratedProject(tmp_path, ""), Runner(), Provider())

    assert result.overall == "failed"
    assert not (tmp_path.parent / "outside.py").exists()
    assert "路径" in result.repairs[-1]["summary"]


def test_automatic_repair_cannot_rewrite_confirmed_requirement_snapshot(tmp_path):
    import pytest
    from agent_factory.repair import FileEdit, RepairPatch, _apply
    snapshot = tmp_path / 'docs' / 'requirements.json'; snapshot.parent.mkdir(); snapshot.write_text('{"items": []}')
    patch = RepairPatch(summary='erase criteria', edits=[FileEdit(path='docs/requirements.json', content='{}')])
    with pytest.raises(ValueError, match='需求'):
        _apply(tmp_path, patch)
    assert snapshot.read_text() == '{"items": []}'
