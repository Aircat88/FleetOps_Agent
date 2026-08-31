from __future__ import annotations

from dataclasses import replace

import pytest
from pydantic import BaseModel, ConfigDict

from fleetops.application.ports.plugin import ServiceKey
from fleetops.application.ports.synthetic import SYNTHETIC_ECHO_SERVICE
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.bootstrap.application import new_fleetops_context
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import ModelCapabilities
from fleetops.plugins.catalog import PluginCatalog
from fleetops.plugins.contracts import (
    CoreServiceBinding,
    ModelInstruction,
    PluginContribution,
    PluginDescriptor,
)
from fleetops.plugins.graph import PluginGraphError, topological_order
from fleetops.plugins.registry import PluginRegistry, PluginRegistryError
from fleetops.tools.core.types import ToolCallIntent
from tests.fixtures.plugins.synthetic import (
    SyntheticConsumer,
    SyntheticConsumerFactory,
    SyntheticEchoTool,
    SyntheticProviderFactory,
)
from fleetops.testing.fake_llm import FakeLLM


@pytest.mark.asyncio
async def test_synthetic_provider_and_consumer_share_a_frozen_view() -> None:
    registry = PluginRegistry(
        PluginCatalog((SyntheticConsumerFactory(), SyntheticProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
    ).configure().freeze()

    assert [item.plugin_id for item in registry.snapshots] == [
        "synthetic_provider", "synthetic_consumer"
    ]
    assert [(owner, tool.name) for owner, tool in registry.tool_contributions] == [
        ("synthetic_consumer", "synthetic_echo")
    ]
    await registry.initialize()
    assert (await registry.health())[1][1].status == "ready"
    await registry.close()
    await registry.close()


@pytest.mark.asyncio
async def test_degraded_plugin_is_operational_during_initialization() -> None:
    class DegradedProviderFactory(SyntheticProviderFactory):
        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)

            async def health():
                from datetime import datetime, timezone
                from fleetops.plugins.contracts import PluginHealth
                return PluginHealth(
                    status="degraded",
                    code="optional_dependency_unavailable",
                    safe_summary="The optional capability is unavailable.",
                    checked_at=datetime.now(timezone.utc),
                )

            module.health = health
            return module

    registry = PluginRegistry(
        PluginCatalog((DegradedProviderFactory(),)),
        configs={"synthetic_provider": {}},
    ).configure().freeze()

    await registry.initialize()
    assert registry.state == "active"
    assert (await registry.health())[0][1].status == "degraded"
    await registry.close()


def test_missing_service_fails_before_module_creation() -> None:
    with pytest.raises(PluginGraphError, match="missing service"):
        topological_order((SyntheticConsumerFactory.descriptor,))


@pytest.mark.asyncio
async def test_initialize_failure_rolls_back_initialized_modules() -> None:
    class FailingProviderFactory(SyntheticProviderFactory):
        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)

            async def fail() -> None:
                raise RuntimeError("boom")

            module.initialize = fail  # type: ignore[method-assign]
            return module

    registry = PluginRegistry(
        PluginCatalog((FailingProviderFactory(),)), configs={"synthetic_provider": {}}
    ).configure().freeze()
    with pytest.raises(PluginRegistryError, match="initialization failed"):
        await registry.initialize()
    assert registry.state == "failed"
    await registry.close()


@pytest.mark.asyncio
async def test_failed_consumer_closes_itself_and_initialized_provider_in_reverse_order() -> None:
    closed: list[str] = []

    class TrackingProviderFactory(SyntheticProviderFactory):
        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)
            original_close = module.close

            async def close() -> None:
                await original_close()
                closed.append("provider")

            module.close = close  # type: ignore[method-assign]
            return module

    class FailingConsumerFactory(SyntheticConsumerFactory):
        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)

            async def fail() -> None:
                raise RuntimeError("consumer boom")

            async def close() -> None:
                closed.append("consumer")

            module.initialize = fail  # type: ignore[method-assign]
            module.close = close  # type: ignore[method-assign]
            return module

    registry = PluginRegistry(
        PluginCatalog((FailingConsumerFactory(), TrackingProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
    ).configure().freeze()

    with pytest.raises(PluginRegistryError, match="initialize: synthetic_consumer"):
        await registry.initialize()

    assert closed == ["consumer", "provider"]


@pytest.mark.asyncio
async def test_application_closes_registry_when_plugin_startup_fails(tmp_path) -> None:
    class FailingProviderFactory(SyntheticProviderFactory):
        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)

            async def fail() -> None:
                raise RuntimeError("boom")

            module.initialize = fail  # type: ignore[method-assign]
            return module

    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
        plugin_catalog=PluginCatalog((FailingProviderFactory(),)),
        plugin_configs={"synthetic_provider": {}},
    )

    with pytest.raises(PluginRegistryError, match="initialize: synthetic_provider"):
        await application.start()

    assert application.plugin_registry is not None
    assert application.plugin_registry.state == "stopped"


def test_provider_replacement_changes_consumer_resolution_not_tool_definition() -> None:
    baseline = PluginRegistry(
        PluginCatalog((SyntheticConsumerFactory(), SyntheticProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
    ).configure().freeze()

    class ReplacementProviderFactory(SyntheticProviderFactory):
        descriptor = PluginDescriptor(
            plugin_id="synthetic_provider", display_name="Synthetic Provider", owner="tests",
            contract_version=1, implementation_id="tests.synthetic-provider-v2",
            implementation_version="2.0.0", provides=SyntheticProviderFactory.descriptor.provides,
        )

        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)
            module.descriptor = self.descriptor
            return module

    replaced = PluginRegistry(
        PluginCatalog((SyntheticConsumerFactory(), ReplacementProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
    ).configure().freeze()
    before = next(item for item in baseline.snapshots if item.plugin_id == "synthetic_consumer")
    after = next(item for item in replaced.snapshots if item.plugin_id == "synthetic_consumer")
    assert before.tools[0]["definition_hash"] == after.tools[0]["definition_hash"]
    assert before.tools[0]["binding_hash"] != after.tools[0]["binding_hash"]


def test_core_service_implementation_version_changes_consumer_binding() -> None:
    def consumer_snapshot(implementation_version: str):
        registry = PluginRegistry(
            PluginCatalog((SyntheticConsumerFactory(),)),
            configs={"synthetic_consumer": {}},
            core_services=(CoreServiceBinding(
                SYNTHETIC_ECHO_SERVICE,
                object(),
                "tests.synthetic-core-provider",
                implementation_version,
            ),),
        ).configure().freeze()
        return registry.snapshots[0]

    before = consumer_snapshot("1.0.0")
    after = consumer_snapshot("2.0.0")
    assert before.tools[0]["definition_hash"] == after.tools[0]["definition_hash"]
    assert before.tools[0]["binding_hash"] != after.tools[0]["binding_hash"]


def test_application_injects_plugin_tools_without_extending_tool_dependencies(tmp_path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
        plugin_catalog=PluginCatalog((SyntheticConsumerFactory(), SyntheticProviderFactory())),
        plugin_configs={"synthetic_provider": {}, "synthetic_consumer": {}},
    )
    assert "synthetic_echo" in application.runtime.toolset.names
    assert "synthetic_echo" in application.agent.tool_names


@pytest.mark.asyncio
async def test_lifecycle_observer_and_inventory_use_safe_transition_records() -> None:
    events = []

    class Observer:
        async def record(self, event) -> None:
            events.append(event)

    class TogglingConsumerFactory(SyntheticConsumerFactory):
        module = None

        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)
            module.degraded = False
            original_health = module.health

            async def health():
                if module.degraded:
                    from datetime import datetime, timezone
                    from fleetops.plugins.contracts import PluginHealth
                    return PluginHealth(
                        status="degraded",
                        code="dependency_degraded",
                        safe_summary="Synthetic dependency is unavailable.",
                        checked_at=datetime.now(timezone.utc),
                    )
                return await original_health()

            module.health = health
            type(self).module = module
            return module

    factory = TogglingConsumerFactory()
    registry = PluginRegistry(
        PluginCatalog((factory, SyntheticProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
        lifecycle_observer=Observer(),
    ).configure().freeze()
    await registry.initialize()
    assert factory.module is not None
    factory.module.degraded = True
    health = await registry.health()
    inventory = registry.inventory()
    await registry.close()

    assert dict(health)["synthetic_consumer"].status == "degraded"
    consumer = next(item for item in inventory if item.plugin_id == "synthetic_consumer")
    assert consumer.implementation_version == "1.0.0"
    assert consumer.status == "degraded"
    assert {item.phase for item in events} == {"initialize", "health", "close"}
    assert all(len(item.correlation_id) >= 16 for item in events)


@pytest.mark.asyncio
async def test_lifecycle_observer_failure_does_not_interrupt_plugin_ownership() -> None:
    class FailingObserver:
        async def record(self, event) -> None:
            raise RuntimeError("audit sink unavailable")

    registry = PluginRegistry(
        PluginCatalog((SyntheticProviderFactory(),)),
        configs={"synthetic_provider": {}},
        lifecycle_observer=FailingObserver(),
    ).configure().freeze()

    await registry.initialize()
    await registry.close()

    assert registry.inventory()[0].status == "stopped"


@pytest.mark.asyncio
async def test_degraded_plugin_tool_stays_visible_but_fails_closed_before_execution(tmp_path) -> None:
    class TogglingConsumerFactory(SyntheticConsumerFactory):
        module = None

        def create(self, config, services, data_dir):
            module = super().create(config, services, data_dir)
            module.degraded = False
            original_health = module.health

            async def health():
                if module.degraded:
                    from datetime import datetime, timezone
                    from fleetops.plugins.contracts import PluginHealth
                    return PluginHealth(
                        status="degraded",
                        code="dependency_degraded",
                        safe_summary="Synthetic dependency is unavailable.",
                        checked_at=datetime.now(timezone.utc),
                    )
                return await original_health()

            module.health = health
            type(self).module = module
            return module

    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    factory = TogglingConsumerFactory()
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
        plugin_catalog=PluginCatalog((factory, SyntheticProviderFactory())),
        plugin_configs={"synthetic_provider": {}, "synthetic_consumer": {}},
    )
    await application.start()
    try:
        assert application.plugin_registry is not None
        assert factory.module is not None
        factory.module.degraded = True
        await application.plugin_registry.health()
        spec = application.sessions._run_spec_factory("demo")
        context = new_fleetops_context(application, actor_id="actor-a", spec=spec)
        outcome = (await application.runtime.tools.invoke_many(
            (ToolCallIntent("call-1", "synthetic_echo", '{"value":"safe"}', True),),
            context,
        ))[0]
    finally:
        await application.close()

    assert "synthetic_echo" in application.runtime.toolset.names
    assert outcome.result.error is not None
    assert outcome.result.error.code == "plugin_unavailable"


def test_plugin_config_models_must_be_frozen_and_forbid_unknown_fields() -> None:
    class MutableConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class MutableConfigFactory(SyntheticProviderFactory):
        config_model = MutableConfig

    registry = PluginRegistry(
        PluginCatalog((MutableConfigFactory(),)), configs={"synthetic_provider": {}},
    )
    with pytest.raises(PluginRegistryError, match="config model must be frozen"):
        registry.configure()


def test_plugin_tool_models_must_be_frozen_and_forbid_unknown_fields() -> None:
    class MutableInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        value: str

    class MutableTool(SyntheticEchoTool):
        input_model = MutableInput

    class MutableConsumerFactory(SyntheticConsumerFactory):
        def create(self, config, services, data_dir):
            del config, data_dir
            service = services.require(self.descriptor.requires[0])
            module = SyntheticConsumer(service)
            module.contribution = PluginContribution(
                tools=(MutableTool(service),),
                instructions=(ModelInstruction("usage", "Use this Tool.", ("synthetic_echo",)),),
            )
            return module

    registry = PluginRegistry(
        PluginCatalog((MutableConsumerFactory(), SyntheticProviderFactory())),
        configs={"synthetic_consumer": {}, "synthetic_provider": {}},
    ).configure()
    with pytest.raises(PluginRegistryError, match="Tool synthetic_echo input model must be frozen"):
        registry.freeze()


@pytest.mark.parametrize(
    ("descriptor_update", "message"),
    [
        (
            {"requires": tuple(ServiceKey(f"required_{index}", 1) for index in range(33))},
            "required service count exceeds limit",
        ),
        (
            {"provides": tuple(ServiceKey(f"provided_{index}", 1) for index in range(33))},
            "provided service count exceeds limit",
        ),
    ],
)
def test_plugin_service_declarations_are_limited_before_module_creation(
    descriptor_update, message
) -> None:
    class TooManyServicesFactory(SyntheticProviderFactory):
        descriptor = replace(SyntheticProviderFactory.descriptor, **descriptor_update)
        created = False

        def create(self, config, services, data_dir):
            type(self).created = True
            return super().create(config, services, data_dir)

    registry = PluginRegistry(
        PluginCatalog((TooManyServicesFactory(),)), configs={"synthetic_provider": {}},
    )
    with pytest.raises(PluginRegistryError, match=message):
        registry.configure()
    assert not TooManyServicesFactory.created
