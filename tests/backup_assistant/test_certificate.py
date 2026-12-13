"""Certificate generation and expiry warning tests."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.backup_assistant.api.certificate import (
    certificate_expiry,
    generate_certificate,
)
from custom_components.backup_assistant.const import (
    CONF_CERTIFICATE,
    CONF_CLIENT_SECRET,
    DOMAIN,
)

from .conftest import AZURE_DATA, FakeDestination


def test_certificate_expiry() -> None:
    """Expiry is read whether the certificate or the key comes first."""
    pem = generate_certificate().pem
    certificate, key = pem.split("-----BEGIN PRIVATE KEY-----")
    key_first = f"-----BEGIN PRIVATE KEY-----{key}{certificate}"
    for value in (pem, key_first):
        expires = certificate_expiry(value)
        assert expires is not None
        assert timedelta(days=364) < expires - dt_util.utcnow() <= timedelta(days=365)
    assert certificate_expiry("not a certificate") is None


async def test_expiry_issue(
    hass: HomeAssistant,
    destination: FakeDestination,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A repair issue appears 30 days ahead and goes away with the entry."""
    data = {k: v for k, v in AZURE_DATA.items() if k != CONF_CLIENT_SECRET}
    data[CONF_CERTIFICATE] = generate_certificate().pem
    entry = MockConfigEntry(domain=DOMAIN, title="Azure", data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    issue_id = f"certificate_expiring_{entry.entry_id}"
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(timedelta(days=340))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
