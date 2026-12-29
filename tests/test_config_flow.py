"""Test manual setup and reauthentication of Rexense gateways."""

from unittest.mock import MagicMock, patch

from aiorexense import (
    RexenseAuthenticationError,
    RexenseClient,
    RexenseConnectionError,
    RexenseError,
    UnsupportedTaxonomyError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.rexense.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import TextSelectorType

from .conftest import CONNECTION, GATEWAY_ID, INFO

pytestmark = pytest.mark.usefixtures("mock_gateway")


async def test_reauth_after_rejected_key(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_gateway: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Recover a failed setup using the original entry, settings, and switch."""
    settings = {
        **CONNECTION,
        CONF_HOST: "gateway.example.com",
        CONF_PORT: 8443,
        CONF_SSL: True,
        CONF_VERIFY_SSL: False,
        CONF_API_KEY: "old-test-key",
    }
    entry = MockConfigEntry(
        domain=DOMAIN, title="Office", data=settings, unique_id=GATEWAY_ID
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    original = entity_registry.async_get("switch.tl0001_switch_1")
    assert original is not None

    mock_gateway.async_start.side_effect = RexenseAuthenticationError
    assert not await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"

    mock_gateway.async_start.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], user_input={CONF_API_KEY: "new-test-key"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {**settings, CONF_API_KEY: "new-test-key"}
    assert entry.title == "Office"
    assert entry.unique_id == GATEWAY_ID
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entity_registry.async_get(original.entity_id).id == original.id
    assert hass.states.get(original.entity_id).state == "on"
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    mock_client.async_stop.assert_awaited_once()


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (RexenseAuthenticationError, "invalid_auth"),
        (RexenseConnectionError, "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (UnsupportedTaxonomyError, "unsupported_gateway"),
        (RuntimeError, "unknown"),
    ],
)
async def test_reauth_error_and_retry(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_gateway: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Failed attempts leave the key untouched and allow a retry without a key."""
    settings = {**CONNECTION, CONF_API_KEY: "previous-key"}
    entry = MockConfigEntry(domain=DOMAIN, data=settings, unique_id=GATEWAY_ID)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    schema = result["data_schema"]
    assert schema is not None
    assert list(schema.schema) == [CONF_API_KEY]
    assert schema.schema[CONF_API_KEY].config["type"] == TextSelectorType.PASSWORD
    assert schema({}) == {CONF_API_KEY: ""}

    mock_client.async_connect.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "rejected-key"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}
    schema = result["data_schema"]
    assert schema is not None
    assert schema({}) == {CONF_API_KEY: ""}
    assert entry.data == settings
    mock_gateway.async_start.assert_not_awaited()
    mock_client.async_stop.assert_awaited_once()

    mock_client.async_connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data == CONNECTION
    assert entry.state is ConfigEntryState.LOADED
    mock_gateway.async_start.assert_awaited_once()
    assert mock_client.async_stop.await_count == 2


async def test_reauth_requires_inventory_access(
    hass: HomeAssistant, mock_gateway: MagicMock
) -> None:
    """Public gateway information alone cannot confirm a key change."""
    settings = {**CONNECTION, CONF_API_KEY: "old-test-key"}
    entry = MockConfigEntry(domain=DOMAIN, data=settings, unique_id=GATEWAY_ID)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with (
        patch.object(RexenseClient, "async_connect", return_value=INFO),
        patch.object(
            RexenseClient, "async_request", side_effect=RexenseAuthenticationError
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_API_KEY: ""}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data == settings
    mock_gateway.async_start.assert_not_awaited()


async def test_reauth_different_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_gateway: MagicMock,
) -> None:
    """Never replace the key if the address now identifies another gateway."""
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN, data={**CONNECTION, CONF_HOST: "192.0.2.2"}, unique_id="other"
    )
    other.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_client.gateway["system"]["sn"] = "OTHER"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "different-key"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    await hass.async_block_till_done()
    assert mock_config_entry.unique_id == GATEWAY_ID
    assert mock_config_entry.data == CONNECTION
    assert other.data[CONF_API_KEY] == ""
    mock_gateway.async_start.assert_not_awaited()
    mock_client.async_stop.assert_awaited_once()


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(CONNECTION, id="without-auth"),
        pytest.param(
            {
                **CONNECTION,
                CONF_HOST: "gateway.example.com",
                CONF_PORT: 8443,
                CONF_API_KEY: "example-key",
                CONF_SSL: True,
                CONF_VERIFY_SSL: False,
            },
            id="authenticated-tls",
        ),
    ],
)
async def test_user_flow(
    hass: HomeAssistant, mock_client: MagicMock, settings: dict[str, object]
) -> None:
    """Create a unique entry and close the configuration socket."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=settings
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Rexense RG5100"
    assert result["data"] == settings
    assert result["result"].unique_id == GATEWAY_ID
    mock_client.async_connect.assert_awaited_once()
    mock_client.async_stop.assert_awaited_once()


async def test_default_connection_fields(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Only a host is required when gateway authentication is disabled."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: CONNECTION[CONF_HOST]}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == CONNECTION
    assert result["result"].unique_id == GATEWAY_ID
    mock_client.async_stop.assert_awaited_once()


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(RexenseAuthenticationError, "invalid_auth", id="authentication"),
        pytest.param(UnsupportedTaxonomyError, "unsupported_gateway", id="taxonomy"),
        pytest.param(RexenseConnectionError, "cannot_connect", id="connection"),
        pytest.param(RexenseError, "cannot_connect", id="protocol"),
        pytest.param(TimeoutError, "cannot_connect", id="timeout"),
        pytest.param(ValueError, "cannot_connect", id="invalid-host"),
        pytest.param(RuntimeError, "unknown", id="unexpected"),
    ],
)
async def test_error_and_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Recover within the same flow after every connection error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_client.async_connect.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=CONNECTION
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    mock_client.async_stop.assert_awaited_once()

    mock_client.async_connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=CONNECTION
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == GATEWAY_ID
    assert mock_client.async_stop.await_count == 2


async def test_duplicate_gateway(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Reject a gateway already configured at another IP address."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={**CONNECTION, CONF_HOST: "192.0.2.2"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    mock_client.async_stop.assert_awaited_once()


@pytest.mark.usefixtures("mock_client")
async def test_invalid_host_recovers(hass: HomeAssistant) -> None:
    """Reject an invalid constructor input without creating a socket."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "custom_components.rexense.config_flow.RexenseGateway",
        side_effect=ValueError,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=CONNECTION
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=CONNECTION
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == GATEWAY_ID


async def test_gateway_without_model(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Use the manufacturer name if the gateway omits an optional model."""
    del mock_client.gateway["system"]["model"]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=CONNECTION
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Rexense gateway"
    assert result["result"].unique_id == GATEWAY_ID


async def test_gateway_identity_from_network(
    hass: HomeAssistant, mock_client: MagicMock, mock_gateway: MagicMock
) -> None:
    """Keep the library's stable network identity when system metadata is absent."""
    info = {
        "code": 0,
        "taxonomy_version": 3,
        "network": {"eth": {"mac": "00:11:22:33:44:55"}},
    }
    mock_client.gateway = info
    mock_gateway.gateway = info
    mock_gateway.unique_id = "001122334455"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=CONNECTION
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Rexense gateway"
    assert result["result"].unique_id == "001122334455"
