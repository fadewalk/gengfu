"""
国内场景工作流模板的防回归校验：
- YAML 可解析、结构完整（id/name/description/triggers/actions）
- 引用的 provider 类型真实存在（防止模板指向不存在的 provider 导致安装即失败）
"""

import glob

import yaml

from keep.providers.providers_factory import ProvidersFactory

GENGFU_TEMPLATES = glob.glob("examples/workflows/gengfu-*.yml")


def test_templates_exist():
    assert len(GENGFU_TEMPLATES) >= 3, f"国内模板应至少 3 条，实际 {len(GENGFU_TEMPLATES)}"


def test_templates_parse_and_structure():
    for path in GENGFU_TEMPLATES:
        data = yaml.safe_load(open(path, encoding="utf-8"))
        workflow = data["workflow"]
        for key in ("id", "name", "description", "triggers", "actions"):
            assert key in workflow, f"{path} 缺少 {key}"
        # 中文模板的 name/description 必须是中文（保证模板页展示为中文）
        assert any("\u4e00" <= ch <= "\u9fff" for ch in workflow["name"]), f"{path} name 非中文"


def test_template_provider_types_exist():
    for path in GENGFU_TEMPLATES:
        data = yaml.safe_load(open(path, encoding="utf-8"))
        for action in data["workflow"]["actions"]:
            provider_type = action["provider"]["type"]
            cls = ProvidersFactory.get_provider_class(provider_type)
            assert cls is not None, f"{path} 引用了不存在的 provider: {provider_type}"


def test_query_workflow_templates_pins_gengfu_first(tmp_path):
    """WorkflowStore.query_workflow_templates 应把 gengfu-* 模板置顶并标记 is_recommended=True。"""
    from keep.api.models.query import QueryDto
    from keep.workflowmanager.workflowstore import WorkflowStore

    def _write(filename: str, workflow_id: str):
        (tmp_path / filename).write_text(
            f"""
workflow:
  id: {workflow_id}
  name: 模板 {workflow_id}
  description: 测试模板 {workflow_id}
  triggers:
    - type: alert
  actions:
    - provider:
        type: dingtalk
""",
            encoding="utf-8",
        )

    # 混合写入更夫与非更夫模板（listdir 顺序不可控，但 gengfu 必须整体置顶）
    _write("a-upstream.yml", "upstream-first")
    _write("b-gengfu.yml", "gengfu-alert")
    _write("c-upstream.yml", "upstream-second")

    workflows, total = WorkflowStore().query_workflow_templates(
        tenant_id="keep",
        workflows_dir=str(tmp_path),
        query=QueryDto(cel=None, limit=1000, offset=0),
    )

    assert total == 3
    ids = [w["workflow_raw_id"] for w in workflows]
    assert ids[0] == "gengfu-alert", f"gengfu 模板应置顶，实际顺序: {ids}"
    assert set(ids[1:]) == {"upstream-first", "upstream-second"}
    assert workflows[0]["is_recommended"] is True
    assert workflows[0]["origin"] == "gengfu"
    assert all(w["is_recommended"] is False for w in workflows[1:])


def test_query_workflow_templates_hidden_and_cel_still_work(tmp_path):
    """接线排序后 hidden_templates 过滤与 query.cel 过滤应照常生效。"""
    from keep.api.models.query import QueryDto
    from keep.workflowmanager.workflowstore import WorkflowStore

    def _write(filename: str, workflow_id: str, description: str):
        (tmp_path / filename).write_text(
            f"""
workflow:
  id: {workflow_id}
  name: 模板 {workflow_id}
  description: {description}
  triggers:
    - type: alert
  actions:
    - provider:
        type: dingtalk
""",
            encoding="utf-8",
        )

    _write("a.yml", "gengfu-alert", "磁盘告警")
    _write("b.yml", "gengfu-hidden", "隐藏模板")
    _write("c.yml", "upstream-other", "其他模板")

    workflows, total = WorkflowStore().query_workflow_templates(
        tenant_id="keep",
        workflows_dir=str(tmp_path),
        query=QueryDto(cel=None, limit=1000, offset=0),
        hidden_templates=["gengfu-hidden"],
    )
    assert total == 2
    assert "gengfu-hidden" not in [w["workflow_raw_id"] for w in workflows]

    workflows, total = WorkflowStore().query_workflow_templates(
        tenant_id="keep",
        workflows_dir=str(tmp_path),
        query=QueryDto(cel='description.contains("磁盘")', limit=1000, offset=0),
    )
    assert total == 1
    assert workflows[0]["workflow_raw_id"] == "gengfu-alert"
    assert workflows[0]["is_recommended"] is True
