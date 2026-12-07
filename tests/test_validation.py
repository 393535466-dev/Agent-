import json

import pytest
from pydantic import ValidationError

from test_generation import branch_spec


def test_missing_sandbox_is_blocked_without_running_generated_code(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.runner import SandboxRunner, ValidationPolicy

    class MissingRuntime:
        def available(self):
            return False

        def run(self, archive, timeout_seconds):
            raise AssertionError("Generated code must not run on the host")

    project = materialize_project(branch_spec(), tmp_path / "project")
    report = SandboxRunner(MissingRuntime()).validate(project.root, ValidationPolicy())

    assert report.sandbox.status == "blocked"
    assert report.overall == "blocked"
    assert report.live_model.status != "passed"
    saved = json.loads((project.root / "validation" / "report.json").read_text())
    assert saved["overall"] == "blocked"


def test_graph_mismatch_never_counts_as_passed(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy

    class WrongGraphRuntime:
        def available(self):
            return True

        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=["receive", "count"], edges=[], offline_passed=True, output="")

    project = materialize_project(branch_spec(), tmp_path / "project")
    report = SandboxRunner(WrongGraphRuntime()).validate(project.root, ValidationPolicy(require_live_model=False))

    assert report.graph.status == "failed"
    assert report.overall == "failed"


def test_mock_success_cannot_claim_real_model_validation(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy

    spec = branch_spec()

    class OfflineRuntime:
        def available(self):
            return True

        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[n.id for n in spec.nodes],
                                   edges=[e.model_dump() for e in spec.edges],
                                   offline_passed=True, output="offline")

    project = materialize_project(spec, tmp_path / "project")
    report = SandboxRunner(OfflineRuntime()).validate(project.root, ValidationPolicy(require_live_model=True))

    assert report.sandbox.status == "passed"
    assert report.graph.status == "passed"
    assert report.live_model.status != "passed"
    assert report.overall != "passed"


def test_validation_policy_rejects_arbitrary_commands_and_mounts():
    from agent_factory.runner import ValidationPolicy

    with pytest.raises(ValidationError):
        ValidationPolicy(command="rm -rf /", mounts=["/:/host"])


def test_always_condition_on_direct_edge_matches_compiled_graph():
    from agent_factory.runner import graph_matches

    spec = branch_spec()
    spec.edges[0].condition = "always"
    actual = [edge.model_dump() for edge in spec.edges]
    actual[0]["condition"] = None

    assert graph_matches(spec, [node.id for node in spec.nodes], actual)


def test_uncovered_branch_cannot_be_reported_as_all_passed(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy

    spec = branch_spec()
    class Runtime:
        def available(self): return True
        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[node.id for node in spec.nodes], edges=[edge.model_dump() for edge in spec.edges],
                                   offline_passed=True, branch_coverage_complete=False, uncovered_branches=["route:otherwise"])
    project = materialize_project(spec, tmp_path / "project")
    report = SandboxRunner(Runtime()).validate(project.root, ValidationPolicy(require_live_model=False))
    assert report.overall == "partial"
    assert report.coverage.status == "blocked"
    assert "otherwise" in report.coverage.detail


def test_validation_uses_confirmed_requirement_snapshot(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.models import RequirementAssessment, RequirementItem
    from agent_factory.runner import SandboxRunner, ValidationPolicy
    spec = branch_spec()
    assessment = RequirementAssessment(summary='产品', items=[RequirementItem(id='model',label='模型',status='confirmed',source='user',value='需要调用模型总结文本')])
    project = materialize_project(spec, tmp_path / 'project', assessment=assessment, material_version=3)
    snapshot = json.loads((project.root / 'docs' / 'requirements.json').read_text())
    assert snapshot['material_version'] == 3 and snapshot['items'][0]['value'] == '需要调用模型总结文本'
    report = SandboxRunner().validate(project.root, ValidationPolicy(require_live_model=False))
    assert report.static.status == 'failed' and '模型' in report.static.detail


def test_unmapped_acceptance_is_not_reported_fully_verified(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.models import RequirementAssessment, RequirementItem
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy
    spec=branch_spec()
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='acceptance',label='验收条件',status='confirmed',source='user',value='用户能够正确处理客户数据')])
    class Runtime:
        def available(self): return True
        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[n.id for n in spec.nodes],edges=[e.model_dump() for e in spec.edges],offline_passed=True)
    project=materialize_project(spec,tmp_path/'project',assessment=assessment,material_version=2)
    report=SandboxRunner(Runtime()).validate(project.root,ValidationPolicy(require_live_model=False))
    assert report.requirements.status=='blocked'
    assert report.overall=='partial'


def test_unmapped_confirmed_function_does_not_count_as_fully_verified(tmp_path):
    from agent_factory.generation import materialize_project
    from agent_factory.models import RequirementAssessment, RequirementItem
    from agent_factory.runner import SandboxEvidence, SandboxRunner, ValidationPolicy
    spec=branch_spec()
    assessment=RequirementAssessment(summary='产品',items=[RequirementItem(id='feature',label='核心功能',status='confirmed',source='user',value='必须向客户发送确认邮件')])
    class Runtime:
        def available(self): return True
        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[n.id for n in spec.nodes],edges=[e.model_dump() for e in spec.edges],offline_passed=True)
    project=materialize_project(spec,tmp_path/'project',assessment=assessment)
    report=SandboxRunner(Runtime()).validate(project.root,ValidationPolicy(require_live_model=False))
    assert report.requirements.status == 'blocked' and report.overall == 'partial'
