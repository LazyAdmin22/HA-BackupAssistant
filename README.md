# Backup Assistant for Home Assistant

[![Home Assistant Marketplace](https://img.shields.io/badge/Home%20Assistant-Marketplace-18BCF2.svg?logo=homeassistant&logoColor=white)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=LazyAdmin22&repository=HA-BackupAssistant&category=integration)
[![Release](https://img.shields.io/github/v/release/LazyAdmin22/HA-BackupAssistant)](https://github.com/LazyAdmin22/HA-BackupAssistant/releases)
[![CI](https://github.com/LazyAdmin22/HA-BackupAssistant/actions/workflows/ci.yml/badge.svg)](https://github.com/LazyAdmin22/HA-BackupAssistant/actions/workflows/ci.yml)

Monitoring, alerts, reports and a cross-location dashboard for Home Assistant's built-in backup system. It also adds an **Azure Blob Storage** backup location that signs in with an Entra ID app (service principal), with no storage account keys.

## Features
- **Azure Blob Storage backup location.** It signs in with an Entra ID certificate or client secret and has the RBAC role *Storage Blob Data Contributor* on just the backup container. It works like any other backup location in Settings → System → Backups, so Home Assistant's own retention applies to it.
- **Monitoring of every backup location**, including built-in ones such as local, network storage (SMB/NFS), OneDrive for Business and Azure Storage:
  - status sensors
  - backup count and total size
  - newest and oldest restore point
  - last successful upload
- **Alerts** for failed backups, failed uploads to individual locations, and locations that go stale or unreachable. Success alerts are optional. Problems also appear under Settings → Repairs.
- **Scheduled HTML reports**, daily or weekly, sent through the built-in SMTP integration or any notify entity.
- **Configuration-only email backup**: an encrypted backup without the database, add-ons or media, sent as an email attachment.
- **Sidebar panel** showing every restore point against every location, with restore, copy-between-locations (with progress), one-step sync of local backups and per-location delete.
- An **automation event** (`backup_assistant_backup_finished`) and a sample **Lovelace dashboard**.

## Requirements
- Home Assistant **2026.10 or newer**, and **2026.11 or newer** to install through the Marketplace. It's developed against 2026.12 on HA OS.
- To email backups and get HTML emails, the built-in **SMTP** integration with a notify entity.
- To use the Azure location, an Azure subscription and permission to create an app registration and role assignments.

## Built-in integrations first
Backup Assistant uses the built-in backup features and integrations wherever they cover a need. Every location below appears under **Settings → System → Backups**. There you can choose it for automatic backups, restore from it, delete from it, and apply retention (keep X copies or Y days, set globally or per location).

| Need | Use | Notes |
|---|---|---|
| OneDrive for Business | Built-in **OneDrive for Business** integration | Add it from **Backup Assistant → OneDrive for Business**, which opens the built-in setup, or add it directly. It uses your own Entra app registration (Application Credentials) |
| Windows SMB share | Built-in **Network storage**: Settings → System → Storage → *Add network storage*, usage **Backup** | HA OS / Supervised. For a domain account, enter the user as `DOMAIN\user`. For a local account, enter just `user`. Needs SMB 2.1 or newer |
| Azure Blob Storage | **Backup Assistant → Azure Blob Storage location** | The built-in Azure Storage integration needs the account key. This one uses Entra ID + RBAC scoped to the container |
| Email | Built-in **SMTP** integration | See [Email setup (SMTP)](#email-setup-smtp) |
| Monitoring, alerts, reports, config backup by email | **Backup Assistant → Monitoring, alerts & reports** | Covers *all* of the locations above |

## Monitoring, alerts & reports
Add **Backup Assistant → Monitoring, alerts & reports** (once). Then choose:
- **A notify entity** (see [Email setup (SMTP)](#email-setup-smtp)). Pick one from the SMTP integration to get HTML email and the config backup attachment. Any other notify entity gets plain-text alerts and reports.
- **Alerts:** failed backups, failed uploads to individual locations, locations that are *stale* (no successful backup for N hours) or *unreachable*, and optionally successful backups. Each location problem also shows up under Settings → Repairs.
- **Scheduled reports:** daily or weekly (Monday) HTML reports. Each one lists every location's status, backup count, total size, newest and oldest restore point and last successful upload, plus the backup runs in the period.
- **Configuration-only email backup:** daily, weekly or on demand. It creates an **encrypted** backup without the database, add-ons or media and emails it, as long as it's under the size limit (20 MB by default). The temporary local copy is then deleted. To restore, go to Settings → System → Backups → ⋮ → *Upload backup*. You need the encryption key from your Emergency Kit.

What you get:
- **Sensors per location:** status (ok / failed / stale / unreachable), last successful backup, backups stored, total size, newest and oldest backup.
- **Summary sensors:** failed runs (7 days), backup runs (7 days), last backup run, locations with problems.
- **Actions:** `backup_assistant.send_report` (optional `days`) and `backup_assistant.email_config_backup`.
- **Event:** `backup_assistant_backup_finished` (state, reason, backup_id, succeeded_agents, failed_agents), for your own automations.

## Email setup (SMTP)
Backup Assistant sends email through Home Assistant's built-in [SMTP integration](https://www.home-assistant.io/integrations/smtp/). In SMTP, **each email address is a separate recipient**, and each recipient becomes its own notify entity. That's why the monitoring screen asks for an entity instead of an email address.

1. **Add the mail server (once).** Settings → Devices & services → **Add integration** → **SMTP**. Enter:
   - **Host** and **Port**: usually `587` with **STARTTLS**, or `465` with **SSL/TLS**
   - **Sender email**, plus an optional **Sender name**
   - **Username** and **Password**, if your server needs them (an app password for providers that use 2-step sign-in)
2. **Add each recipient.** On the SMTP integration's page, select **Add recipient**, then enter the **Email** address and a **Name**. Home Assistant creates a notify entity for that address, for example `notify.backup_alerts`.
3. **Choose it in Backup Assistant.** Settings → Devices & services → Backup Assistant → **Monitoring, alerts & reports** → **Configure** → *Email / notification entity*.
4. **Test it.** Run the action `backup_assistant.send_report` from Developer tools → Actions.

Tips:
- **Several people:** the monitoring settings take one notify entity, so send to a distribution list, group or shared mailbox address that reaches everyone.
- **Microsoft 365:** password-based SMTP sign-in (SMTP AUTH) is being retired. Use an [SMTP relay connector](https://learn.microsoft.com/exchange/mail-flow-best-practices/how-to-set-up-a-multifunction-device-or-application-to-send-email-using-microsoft-365-or-office-365) (send from your public IP to your tenant's MX endpoint on port 25) or Direct Send (internal recipients only). Neither needs a password.
- **Gmail / Outlook.com:** use `smtp.gmail.com` or `smtp-mail.outlook.com` on port 587 with STARTTLS and an app password.
- **Attachments:** the configuration backup is only sent through an **SMTP** notify entity, because other notify services can't carry attachments. Check your mail server's size limit against *Maximum attachment size*.

## Install (Home Assistant Marketplace)
Starting with Home Assistant 2026.11, HACS is built in as the **Marketplace**. You need an admin account and a GitHub account connected to the Marketplace (it asks you to sign in the first time).

**One click:**

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=LazyAdmin22&repository=HA-BackupAssistant&category=integration)

**Or step by step:**
1. Open Settings → **Marketplace**. The first time, accept the community-content warning.
2. Select **Add from link** (top right), enter `LazyAdmin22/HA-BackupAssistant` under **GitHub link**, then select **Add**. If you're asked for a **Type**, choose **Integration**.
3. Open **Backup Assistant** and select **Install**. Check the version, then select **Install** again.
4. Restart Home Assistant when Settings → System → **Repairs** asks you to.
5. If the setup screen didn't open on its own, go to Settings → Devices & services → **Add integration** → **Backup Assistant**.

**Updates** appear under Settings → **Updates**. The Marketplace checks custom repositories for new releases every 48 hours.

> **Icon:** the Backup Assistant icon appears in Settings → Devices & services after you install and restart. On the Marketplace page it only appears once Backup Assistant is accepted into the Marketplace catalog. Once it is, you can also find it by searching the Marketplace instead of using **Add from link**.

**Without the Marketplace** (for example Home Assistant 2026.10): copy `custom_components/backup_assistant` from the [latest release](https://github.com/LazyAdmin22/HA-BackupAssistant/releases/latest) into `/config/custom_components/`, then restart Home Assistant.

## Azure Blob Storage setup
Backup Assistant signs in with an Entra ID app registration and a certificate, which is Microsoft's recommended option for an app running outside Azure without a managed identity. No account keys or secrets are needed. You need permission to create app registrations and role assignments (for example *Application Developer* plus *Owner* on the subscription).

1. In Home Assistant, go to **Settings → Devices & services → Add integration → Backup Assistant**. If Backup Assistant is already listed there, open it and use its add button instead (not **Reconfigure**).
2. Choose **Azure Blob Storage location → Create a certificate for me**, then enter a storage account and container name. They're created if they don't exist.
3. Home Assistant creates the key pair and shows a command containing the public certificate. Keep this window open.
4. Open [Azure Cloud Shell](https://shell.azure.com) and make sure it's **Bash**. If the prompt starts with `PS`, choose **Switch to Bash**. Paste the whole command and run it.
5. Enter the tenant ID and client ID that the command prints into the Home Assistant window. Azure can take up to 10 minutes to apply them, so if it fails, wait and submit again.
6. Turn on the new location for automatic backups: **Settings → System → Backups → Configure backup settings → Locations**. It's off until you do. It's listed as **Backup Assistant**, or as **Backup Assistant: Azure Blob <account>/<container>** if you add more than one. To copy the backups you already have, use [Sync local backups](#copy-and-sync-backups).

To run a downloaded copy of the script instead, upload it to Cloud Shell and replace `bash <(curl ...)` in the command with `bash setup-azure.sh`.

The private key never leaves Home Assistant.

The [setup script](scripts/setup-azure.sh) is safe to run again. It creates only what's missing:
- a storage account with shared-key access and public blob access off, and TLS 1.2 or newer
- 14-day blob and container soft delete (if not already on), so deleted backups can be recovered
- the container
- an app registration with your certificate
- the *Storage Blob Data Contributor* role on just that container

It doesn't change the access settings of a storage account that already exists. It uses the current subscription (`az account set -s <name>` changes it).

**Don't** add lifecycle-delete rules. Home Assistant's retention decides what gets deleted.

### Renewing the certificate
Generated certificates are valid for one year. A repair issue appears 30 days before expiry. Select **Reconfigure** on the entry, choose **Create a certificate for me**, and run the command shown. The old certificate keeps working until you finish.

### Using your own certificate or a client secret
Choose **Use my own certificate or client secret** and enter the storage account, container, tenant ID, client ID, and either a PEM (certificate and private key) or a secret. A certificate is recommended. To create the Azure resources by hand:

```bash
az storage account create -g <rg> -n <account> --sku Standard_LRS \
  --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false
az storage container-rm create -g <rg> --storage-account <account> -n home-assistant-backups

az ad app create --display-name "HA Backup Assistant"          # note appId
az ad sp create --id <appId>
az ad app credential reset --id <appId> --cert @cert.pem --append

az role assignment create --assignee <appId> --role "Storage Blob Data Contributor" \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Storage/storageAccounts/<account>/blobServices/default/containers/home-assistant-backups"
```

### Optional hardening
- If your public IP address is static, limit the storage account firewall to it (Networking → *Enabled from selected networks*). Run the setup first, and remember that a changed address stops backups.
- Standard_LRS keeps all copies in one datacentre. Use ZRS or GRS if you want backups to survive losing it.

## Dashboard
- **Sidebar panel: Backup Assistant** (admins only; it appears once monitoring is set up). It shows:
  - a summary
  - every location's health
  - a **restore points by location** matrix: which locations hold each backup, whether it's encrypted, and failed uploads
  - recent backup runs

  Per backup you can **Restore** (choose the source location; it uses the stored encryption key unless you enter one), **Copy** it to other locations, or **Delete** it from selected locations.
- **Lovelace:** [`docs/lovelace-dashboard.yaml`](docs/lovelace-dashboard.yaml) uses only built-in cards. Its location table updates itself as you add locations.

## Copy and sync backups
Both are in the **Backup Assistant** sidebar panel, under **Restore points by location**.

- **Sync local backups** (button at the top right of that section) copies every backup in local storage to other locations that don't have it yet, for example after adding a new location:
  1. Select **Sync local backups**.
  2. Untick any location you want to leave out. The dialog shows how many copies it will make and their total size.
  3. Select **Start**.
- **Copy** (on a backup's row) copies that one backup to the locations you pick.

**Copy status**, above the tables, shows overall progress and each copy's state: waiting, percentage, copied, already there, or why it failed. Select **Dismiss** to clear it.

Good to know:
- Copies run one at a time in the background, so you can close the panel. A Home Assistant restart stops them, and there's no stop button. Run the sync again to copy what's still missing.
- Files are copied unchanged, so an encrypted backup stays encrypted and an unencrypted one stays unencrypted.
- Retention still applies: a location that keeps fewer copies removes the extra ones at the next automatic backup.
- Sync is something you run by hand. For new backups, select the locations in the automatic backup settings.

## Security notes
- Azure: the app only needs *Storage Blob Data Contributor* on the backup container. Turning off shared-key access on the storage account (see above) means a leaked key can't be used, because there isn't one.
- The certificate and private key (or client secret) are stored in Home Assistant's `.storage` folder, like other integration credentials. Protect your Home Assistant backups and host accordingly.
- Configuration backups are only emailed when they are **encrypted** with your backup encryption key. Without that key, the email attachment is useless.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Automatic backups aren't uploaded to Azure | Under **Settings → System → Backups → Configure backup settings → Locations**, turn on **Backup Assistant** (the Azure location). For backups already missed, use [Copy or Sync local backups](#copy-and-sync-backups). |
| "Access was denied" while adding Azure | The role assignment is missing, has the wrong scope, or hasn't taken effect yet (wait up to 10 minutes). Also check the storage account firewall. |
| Cloud Shell: "ResourceUnavailable: Program 'setup-azure.sh' failed to run" | You're in PowerShell. Switch to **Bash** and run it with `bash setup-azure.sh ...`. |
| Setup script: "--cert must be the long text..." | Copy the whole value after `--cert` from the command Home Assistant shows. It starts with `MII`. |
| No **Sync local backups** button | Press **Ctrl+F5** (in the app, reset the frontend cache). The button needs local storage and at least one other location. |
| Azure location goes to *re-authenticate* | The certificate or secret expired or was removed from the app registration. Use **Reconfigure** to create or supply a new one. |
| Email backup: "needs a notify entity from the SMTP integration" | Choose the SMTP integration's notify entity in Backup Assistant's monitoring options. |
| Email backup: "over the email limit" | Raise *Maximum attachment size* (check your mail server's limit) or reduce what's in `/config`. |
| All locations show *Stale* right after setup | No successful backup within the stale period yet. Run a backup, or set *Stale after* to 0. |

Turn on debug logging with:
```yaml
logger:
  logs:
    custom_components.backup_assistant: debug
```

## Development
Tests use `pytest-homeassistant-custom-component` and run on Linux in CI:
```bash
uv sync --group dev
uv run pytest
```

## License
[MIT](LICENSE)
