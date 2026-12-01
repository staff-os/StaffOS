from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY


def test_runtime_registry_display_order_and_names():
    specs = sorted(RUNTIME_REGISTRY.all_runtimes(), key=lambda spec: spec.order)

    assert [(spec.runtime_id, spec.display_name, spec.order) for spec in specs] == [
        ("qwenpaw", "千问智能体引擎", 0),
        ("openclaw", "全能员工引擎", 1),
        ("hermes", "Hermes 员工引擎", 2),
        ("dataagent", "DataAgent", 3),
    ]
