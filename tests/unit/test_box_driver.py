

def test_updates_plugin_goes_to_the_global_plugins_folder(tmp_path):
    from hindsight.box import driver
    src = tmp_path / "work" / "index.ts"
    src.parent.mkdir()
    src.write_text("export default {}")
    cfg = tmp_path / "home" / ".config" / "opencode"
    assert driver.install_updates_plugin(cfg, src)
    assert (cfg / "plugins" / "hindsight-updates" / "index.ts").read_text() == "export default {}"
    assert not driver.install_updates_plugin(cfg, tmp_path / "missing.ts")


def test_worker_config_carries_the_model_options(tmp_path):
    import json
    from hindsight.box import driver
    task = {"model": "sail-research/zai-org/GLM-5.3-Flash", "api_key": "placeholder",
            "base_url": "https://api.example/v1", "model_options": {"reasoningEffort": "low"}}
    driver.write_opencode_config(tmp_path, task)
    cfg = json.loads((tmp_path / "opencode.json").read_text())
    entry = cfg["provider"]["sail-research"]["models"]["zai-org/GLM-5.3-Flash"]
    assert entry["options"] == {"reasoningEffort": "low"}
    # A config already there (an answer turn) still gets them.
    (tmp_path / "opencode.json").write_text(json.dumps(
        {"provider": {"sail-research": {"models": {"zai-org/GLM-5.3-Flash": {"name": "x"}}}}}))
    driver.write_opencode_config(tmp_path, task)
    cfg = json.loads((tmp_path / "opencode.json").read_text())
    assert cfg["provider"]["sail-research"]["models"]["zai-org/GLM-5.3-Flash"]["options"] == \
        {"reasoningEffort": "low"}


def test_the_worker_task_asks_for_low_reasoning_by_default():
    from hindsight.config import HindsightConfig
    assert HindsightConfig().models.worker_options == {"reasoningEffort": "low"}
