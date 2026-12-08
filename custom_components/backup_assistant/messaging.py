"""Alerts, reports and the config-only email backup.

Email goes through a notify entity. When that entity belongs to the native
SMTP integration, messages are sent as HTML and may carry attachments
(``smtp.send_message``). Any other notify entity receives a plain-text
message via ``notify.send_message``.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from uuid import uuid4

from homeassistant.components.backup import BackupManagerError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALERT_ON_FAILURE,
    CONF_ALERT_ON_SUCCESS,
    CONF_EMAIL_MAX_MB,
    CONF_NOTIFY_ENTITY,
    DOMAIN,
    EMAIL_BACKUP_MARKER,
    LOGGER,
    MEDIA_SUBDIR,
    STATUS_OK,
)
from .history import BackupRun
from .monitor import BackupMonitorCoordinator, BackupStatus, get_manager

SMTP_DOMAIN = "smtp"


def human_size(size: int | None) -> str:
    """Format bytes for humans."""
    if size is None:
        return "–"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def _when(value: datetime | None) -> str:
    if value is None:
        return "never"
    return dt_util.as_local(value).strftime("%Y-%m-%d %H:%M")


def _notify_entity(entry: ConfigEntry) -> str:
    if not (entity_id := entry.options.get(CONF_NOTIFY_ENTITY)):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_notify_entity"
        )
    return entity_id


def _is_smtp(hass: HomeAssistant, entity_id: str) -> bool:
    entity = er.async_get(hass).async_get(entity_id)
    return entity is not None and entity.platform == SMTP_DOMAIN


async def async_send(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subject: str,
    text: str,
    html: str | None = None,
    attachment: tuple[str, str] | None = None,
) -> None:
    """Send a message. ``attachment`` is (media_content_id, filename)."""
    entity_id = _notify_entity(entry)
    if _is_smtp(hass, entity_id):
        data: dict = {"title": subject, "message": text}
        if html:
            data["html"] = html
        if attachment:
            data["attachments"] = [
                {
                    "media_source": {
                        "media_content_id": attachment[0],
                        "media_content_type": "application/x-tar",
                    },
                    "filename": attachment[1],
                }
            ]
        await hass.services.async_call(
            SMTP_DOMAIN,
            "send_message",
            data,
            target={"entity_id": entity_id},
            blocking=True,
        )
        return
    if attachment:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="attachment_needs_smtp"
        )
    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": entity_id, "title": subject, "message": text},
        blocking=True,
    )


def _agent_names(status: BackupStatus | None, agent_ids: list[str]) -> str:
    names = [
        status.agents[a].name if status and a in status.agents else a for a in agent_ids
    ]
    return ", ".join(names) or "none"


async def async_alert_run(
    hass: HomeAssistant,
    entry: ConfigEntry,
    run: BackupRun,
    status: BackupStatus | None,
) -> None:
    """Send an alert for a finished backup run, if configured."""
    failed = run.state != "completed" or bool(run.failed_agents)
    if failed and not entry.options.get(CONF_ALERT_ON_FAILURE, True):
        return
    if not failed and not entry.options.get(CONF_ALERT_ON_SUCCESS, False):
        return
    if not entry.options.get(CONF_NOTIFY_ENTITY):
        return

    title = "FAILED" if failed else "succeeded"
    subject = f"Home Assistant backup {title}: {run.name or 'backup'}"
    lines = [
        f"Backup: {run.name or 'unknown'}" + (" (automatic)" if run.automatic else ""),
        f"Result: {run.state}" + (f" ({run.reason})" if run.reason else ""),
        f"Finished: {_when(dt_util.parse_datetime(run.finished))}",
        f"Duration: {int(run.duration)} s",
        f"Size: {human_size(run.size)}",
        f"Stored in: {_agent_names(status, run.succeeded_agents)}",
    ]
    if run.failed_agents:
        lines.append(f"FAILED to upload to: {_agent_names(status, run.failed_agents)}")
    text = "\n".join(lines)
    html = (
        f"<h2>{escape(subject)}</h2><ul>"
        + "".join(f"<li>{escape(line)}</li>" for line in lines)
        + "</ul>"
    )
    await async_send(hass, entry, subject, text, html)


def build_report(status: BackupStatus, runs: list[BackupRun]) -> tuple[str, str, str]:
    """Return (subject, text, html) for a backup report."""
    problems = [a for a in status.agents.values() if a.status != STATUS_OK]
    subject = (
        f"Home Assistant backup report: {len(problems)} location(s) need attention"
        if problems
        else "Home Assistant backup report: all locations OK"
    )
    headers = [
        "Location",
        "Status",
        "Backups",
        "Total size",
        "Newest",
        "Oldest",
        "Last successful upload",
    ]
    rows = [
        [
            agent.name,
            agent.status,
            str(agent.backup_count),
            human_size(agent.total_size),
            _when(agent.newest_backup),
            _when(agent.oldest_backup),
            _when(agent.last_success),
        ]
        for agent in sorted(status.agents.values(), key=lambda a: a.name)
    ]
    run_headers = ["Finished", "Backup", "Result", "Size", "Failed locations"]
    run_rows = [
        [
            _when(dt_util.parse_datetime(run.finished)),
            run.name or "–",
            run.state + (f" ({run.reason})" if run.reason else ""),
            human_size(run.size),
            _agent_names(status, run.failed_agents) if run.failed_agents else "–",
        ]
        for run in reversed(runs)
    ]
    summary = (
        f"{len(runs)} backup run(s) in this period, "
        f"{sum(1 for r in runs if r.state != 'completed')} failed."
    )

    text = "\n".join(
        [subject, "", summary, ""]
        + [" | ".join(row) for row in [headers, *rows]]
        + ["", "Runs:"]
        + [" | ".join(row) for row in run_rows]
    )

    def table(head: list[str], body: list[list[str]]) -> str:
        cell = 'style="border:1px solid #ccc;padding:4px 8px;text-align:left"'
        return (
            '<table style="border-collapse:collapse">'
            + "<tr>"
            + "".join(f"<th {cell}>{escape(h)}</th>" for h in head)
            + "</tr>"
            + "".join(
                "<tr>" + "".join(f"<td {cell}>{escape(c)}</td>" for c in row) + "</tr>"
                for row in body
            )
            + "</table>"
        )

    runs_html = table(run_headers, run_rows) if run_rows else "<p>None</p>"
    html = (
        f"<h2>{escape(subject)}</h2><p>{escape(summary)}</p>"
        f"<h3>Backup locations</h3>{table(headers, rows)}"
        f"<h3>Backup runs</h3>{runs_html}"
    )
    return subject, text, html


async def async_send_report(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: BackupMonitorCoordinator,
    days: int,
) -> None:
    """Refresh status and email a report covering the last ``days`` days."""
    await coordinator.async_refresh()
    runs = coordinator.history.since(dt_util.utcnow() - timedelta(days=days))
    subject, text, html = build_report(coordinator.data, runs)
    await async_send(hass, entry, subject, text, html)


async def async_email_config_backup(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: BackupMonitorCoordinator,
) -> None:
    """Create an encrypted config-only backup and email it.

    The backup excludes the database, add-ons, media and share folders, so it
    stays small. It is created on the local backup location, attached to an
    email (via a temporary file in the local media folder, which the native
    SMTP integration can attach), then removed again.
    """
    entity_id = _notify_entity(entry)
    if not _is_smtp(hass, entity_id):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="attachment_needs_smtp"
        )
    manager = get_manager(hass)
    password = manager.config.data.create_backup.password
    if not password:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_backup_password"
        )
    if not manager.local_backup_agents:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_local_agent"
        )
    local_agent_id = next(iter(manager.local_backup_agents))
    media_root = hass.config.media_dirs.get("local") or next(
        iter(hass.config.media_dirs.values()), None
    )
    if not media_root:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_media_dir"
        )

    marker = uuid4().hex
    coordinator.internal_job_marker = marker
    try:
        try:
            await manager.async_create_backup(
                agent_ids=[local_agent_id],
                extra_metadata={EMAIL_BACKUP_MARKER: marker},
                include_addons=None,
                include_all_addons=False,
                include_database=False,
                include_folders=None,
                include_homeassistant=True,
                name=f"Config only (email) {dt_util.now().strftime('%Y-%m-%d %H:%M')}",
                password=password,
            )
        except BackupManagerError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="backup_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        backups, _ = await manager.async_get_backups()
        backup = next(
            (
                b
                for b in backups.values()
                if b.extra_metadata.get(EMAIL_BACKUP_MARKER) == marker
            ),
            None,
        )
        if backup is None or local_agent_id not in backup.agents:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="backup_failed",
                translation_placeholders={"error": "backup not found"},
            )
        try:
            await _async_send_backup_file(
                hass, entry, manager, local_agent_id, backup, Path(media_root)
            )
        finally:
            await manager.async_delete_backup(
                backup.backup_id, agent_ids=[local_agent_id]
            )
    finally:
        coordinator.internal_job_marker = None


async def _async_send_backup_file(
    hass, entry, manager, local_agent_id, backup, media_root: Path
) -> None:
    agent_info = backup.agents[local_agent_id]
    if not agent_info.protected:
        # Never email an unencrypted copy of secrets.yaml & co.
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="backup_not_encrypted"
        )
    max_bytes = int(entry.options.get(CONF_EMAIL_MAX_MB, 20)) * 1024 * 1024
    if agent_info.size > max_bytes:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="backup_too_large",
            translation_placeholders={
                "size": human_size(agent_info.size),
                "limit": human_size(max_bytes),
            },
        )

    filename = f"{backup.name.replace(':', '-').replace(' ', '_')}.tar"
    folder = media_root / MEDIA_SUBDIR
    path = folder / filename
    agent = manager.backup_agents[local_agent_id]
    stream = await agent.async_download_backup(backup.backup_id)

    def _open():
        folder.mkdir(parents=True, exist_ok=True)
        return path.open("wb")

    handle = await hass.async_add_executor_job(_open)
    try:
        async for chunk in stream:
            await hass.async_add_executor_job(handle.write, chunk)
    finally:
        await hass.async_add_executor_job(handle.close)

    try:
        text = (
            f"Attached is an encrypted, configuration-only backup of Home Assistant "
            f"({backup.name}, {human_size(agent_info.size)}).\n\n"
            "It contains your configuration but not the history database, "
            "add-ons or media.\n\n"
            "To restore: Settings > System > Backups > ⋮ > Upload backup, then "
            "restore it. You need the backup encryption key from your Home "
            "Assistant Emergency Kit."
        )
        await async_send(
            hass,
            entry,
            f"Home Assistant configuration backup: {backup.name}",
            text,
            "<p>" + escape(text).replace("\n", "<br>") + "</p>",
            attachment=(
                f"media-source://media_source/local/{MEDIA_SUBDIR}/{filename}",
                filename,
            ),
        )
        LOGGER.info("Emailed configuration backup %s", backup.name)
    finally:
        await hass.async_add_executor_job(shutil.rmtree, folder, True)
