# Backup Assistant for Home Assistant

Monitoring, alerts and reports for Home Assistant's built-in backup system. It also adds an Azure Blob Storage backup location that signs in with an Entra ID app (service principal), with no storage account keys.

## Built-in integrations first
Backup Assistant uses the built-in backup features and integrations wherever they cover a need. Every location below appears under **Settings → System → Backups**. There you can choose it for automatic backups, restore from it, delete from it, and apply retention (keep X copies or Y days, set globally or per location).

| Need | Use | Notes |
|---|---|---|
| OneDrive for Business | Built-in **OneDrive for Business** integration | Uses your own Entra app registration (Application Credentials) |
| Windows SMB share | Built-in **Network storage**: Settings → System → Storage → *Add network storage*, usage **Backup** | HA OS / Supervised. For a domain account, enter the user as `DOMAIN\user`. For a local account, enter just `user`. Needs SMB 2.1 or newer |
| Azure Blob Storage | **Backup Assistant → Azure Blob Storage location** | The built-in Azure Storage integration needs the account key. This one uses Entra ID + RBAC scoped to the container |
| Email | Built-in **SMTP** integration | Microsoft 365: use an SMTP relay connector or Direct Send, because basic-auth SMTP AUTH is being retired |
| Monitoring, alerts, reports, config backup by email | **Backup Assistant → Monitoring, alerts & reports** | Covers *all* of the locations above |

## Monitoring, alerts & reports
Add **Backup Assistant → Monitoring, alerts & reports** (once). Then choose:
- **A notify entity.** Pick one from the SMTP integration to get HTML email and the config backup attachment. Any other notify entity gets plain-text alerts and reports.
- **Alerts:** failed backups, failed uploads to individual locations, locations that are *stale* (no successful backup for N hours) or *unreachable*, and optionally successful backups. Each location problem also shows up under Settings → Repairs.
- **Scheduled reports:** daily or weekly (Monday) HTML reports. Each one lists every location's status, backup count, total size, newest and oldest restore point and last successful upload, plus the backup runs in the period.
- **Configuration-only email backup:** daily, weekly or on demand. It creates an **encrypted** backup without the database, add-ons or media and emails it, as long as it's under the size limit (20 MB by default). The temporary local copy is then deleted. To restore, go to Settings → System → Backups → ⋮ → *Upload backup*. You need the encryption key from your Emergency Kit.

What you get:
- **Sensors per location:** status (ok / failed / stale / unreachable), last successful backup, backups stored, total size, newest and oldest backup.
- **Summary sensors:** failed runs (7 days), backup runs (7 days), last backup run, locations with problems.
- **Actions:** `backup_assistant.send_report` (optional `days`) and `backup_assistant.email_config_backup`.
- **Event:** `backup_assistant_backup_finished` (state, reason, backup_id, succeeded_agents, failed_agents), for your own automations.

## Install (HACS)
1. HACS → ⋮ → *Custom repositories* → add this repo as an **Integration**.
2. Install **Backup Assistant**, then restart Home Assistant.
3. Settings → Devices & services → *Add integration* → **Backup Assistant**.

## Azure Blob Storage setup

### 1. Create the storage account and container
```bash
az storage account create -g <rg> -n <account> --sku Standard_LRS \
  --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false
az storage container create --account-name <account> -n home-assistant-backups --auth-mode login
```
`--allow-shared-key-access false` turns off account keys completely, so only Entra ID identities can reach the data.

Recommended:
- Turn on blob soft delete for 7 days or more.
- **Don't** add lifecycle-delete rules. Home Assistant's retention decides what gets deleted.

### 2. Create the app registration (service principal) with a certificate
```bash
# Self-signed cert, valid 2 years; the PEM holds both the cert and the private key
openssl req -x509 -newkey rsa:3072 -nodes -days 730 -subj "/CN=ha-backup-assistant" \
  -keyout key.pem -out cert.pem
cat cert.pem key.pem > ha-backup-assistant.pem

az ad app create --display-name "HA Backup Assistant"          # note appId
az ad sp create --id <appId>
az ad app credential reset --id <appId> --cert @cert.pem --append
```

### 3. Grant data access to just the container
```bash
az role assignment create --assignee <appId> --role "Storage Blob Data Contributor" \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Storage/storageAccounts/<account>/blobServices/default/containers/home-assistant-backups"
```
The role assignment can take up to 10 minutes to start working.

### 4. Add it in Home Assistant
Enter these values:
- storage account name
- container
- tenant ID
- client (app) ID
- the contents of `ha-backup-assistant.pem`

A client secret also works instead of a certificate. A certificate is recommended.

The setup writes, reads and deletes a small test file to confirm access. When a credential expires, Home Assistant asks you to re-authenticate. To rotate a certificate ahead of time, use **Reconfigure** on the entry.

## Development
Tests use `pytest-homeassistant-custom-component` and run on Linux in CI:
```bash
uv sync --group dev
uv run pytest
```

## Dashboard
- **Sidebar panel: Backup Assistant** (admins only; it appears once monitoring is set up). It shows:
  - a summary
  - every location's health
  - a **restore points by location** matrix: which locations hold each backup, whether it's encrypted, and failed uploads
  - recent backup runs

  Per backup you can **Restore** (choose the source location; it uses the stored encryption key unless you enter one), **Copy** it to locations that don't have it yet (the file is copied unchanged, so encryption is kept), or **Delete** it from selected locations.
- **Lovelace:** [`docs/lovelace-dashboard.yaml`](docs/lovelace-dashboard.yaml) uses only built-in cards. Its location table updates itself as you add locations.
