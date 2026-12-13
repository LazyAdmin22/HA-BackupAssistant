#!/usr/bin/env bash
# Set up Azure Blob Storage for Backup Assistant. Run it in Azure Cloud Shell (Bash).
# Home Assistant shows the exact command, including your public certificate.
# Safe to run again: it only creates what is missing.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: setup-azure.sh --account NAME --cert BASE64 [options]

  --account NAME          storage account (created if missing)
  --cert BASE64           public certificate shown by Home Assistant
  --container NAME        default: home-assistant-backups
  --resource-group NAME   for a new storage account; default: ha-backup-rg
  --location REGION       for a new resource group, e.g. canadacentral
  --app-id ID             use this existing app registration
  --app-name NAME         default: HA Backup Assistant (ACCOUNT)

Uses the current subscription; change it first with: az account set -s NAME
EOF
}

die() {
  echo "Error: $*" >&2
  exit 1
}

ACCOUNT="" CERT="" CONTAINER="home-assistant-backups" RG="ha-backup-rg"
LOCATION="" APP_ID="" APP_NAME=""

while [ $# -gt 0 ]; do
  case "$1" in
    -h | --help) usage; exit 0 ;;
    --account | --cert | --container | --resource-group | --location | --app-id | --app-name)
      [ $# -ge 2 ] || die "$1 needs a value" ;;
    *) usage >&2; die "unknown option $1" ;;
  esac
  case "$1" in
    --account) ACCOUNT="$2" ;;
    --cert) CERT="$2" ;;
    --container) CONTAINER="$2" ;;
    --resource-group) RG="$2" ;;
    --location) LOCATION="$2" ;;
    --app-id) APP_ID="$2" ;;
    --app-name) APP_NAME="$2" ;;
  esac
  shift 2
done

[[ "$ACCOUNT" =~ ^[a-z0-9]{3,24}$ ]] || die "--account must be 3-24 lowercase letters and digits"
[[ "$CONTAINER" =~ ^[a-z0-9-]{3,63}$ ]] || die "--container is not a valid container name"
# Check it really is a certificate before creating anything in Azure.
if ! [[ "$CERT" =~ ^[A-Za-z0-9+/=]+$ ]] ||
  ! base64 -d <<<"$CERT" 2>/dev/null | openssl x509 -inform DER -noout 2>/dev/null; then
  die "--cert must be the long text after --cert in the command Home Assistant shows (starts with MII)"
fi
APP_NAME="${APP_NAME:-HA Backup Assistant ($ACCOUNT)}"
[[ "$APP_NAME" != *"'"* ]] || die "--app-name cannot contain a quote"

TENANT_ID=$(az account show --query tenantId -o tsv) || die "sign in first: az login"
echo "Subscription: $(az account show --query name -o tsv)"

# --- storage account ----------------------------------------------------------
FOUND_RG=$(az storage account list --query "[?name=='$ACCOUNT'].resourceGroup | [0]" -o tsv)
if [ -n "$FOUND_RG" ]; then
  RG="$FOUND_RG"
  echo "Using storage account $ACCOUNT in resource group $RG (its settings are not changed)."
else
  if [ "$(az group exists -n "$RG")" != "true" ]; then
    [ -n "$LOCATION" ] || read -rp "Azure region for the new resources (e.g. canadacentral): " LOCATION
    az group create -n "$RG" -l "$LOCATION" -o none
  fi
  echo "Creating storage account $ACCOUNT..."
  az storage account create -g "$RG" -n "$ACCOUNT" ${LOCATION:+-l "$LOCATION"} \
    --kind StorageV2 --sku Standard_LRS --min-tls-version TLS1_2 \
    --allow-blob-public-access false --allow-shared-key-access false -o none
fi

# Soft delete lets you recover deleted backups. Existing settings are kept.
soft_delete() { # policy name, enable flag, days flag
  local enabled
  enabled=$(az storage account blob-service-properties show --account-name "$ACCOUNT" -g "$RG" \
    --query "$1.enabled" -o tsv)
  if [ "$enabled" != "true" ]; then
    az storage account blob-service-properties update --account-name "$ACCOUNT" -g "$RG" \
      "$2" true "$3" 14 -o none
    echo "Turned on 14-day soft delete ($1)."
  fi
}
soft_delete deleteRetentionPolicy --enable-delete-retention --delete-retention-days
soft_delete containerDeleteRetentionPolicy \
  --enable-container-delete-retention --container-delete-retention-days

# container-rm uses the management API, so no data role is needed to create it.
if [ "$(az storage container-rm exists --storage-account "$ACCOUNT" -g "$RG" -n "$CONTAINER" --query exists -o tsv)" != "true" ]; then
  echo "Creating container $CONTAINER..."
  az storage container-rm create --storage-account "$ACCOUNT" -g "$RG" -n "$CONTAINER" -o none
fi

# --- app registration ---------------------------------------------------------
if [ -z "$APP_ID" ]; then
  # Only apps you own, so someone else's app with the same name is never used.
  APP_ID=$(az ad app list --show-mine --query "[?displayName=='$APP_NAME'].appId" -o tsv)
  [ "$(wc -w <<<"$APP_ID")" -le 1 ] || die "several apps are named '$APP_NAME'; pass --app-id"
fi
if [ -z "$APP_ID" ]; then
  echo "Creating app registration '$APP_NAME'..."
  APP_ID=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \
    --query appId -o tsv)
fi

# Entra ID can take a moment to see new objects, so retry.
retry() {
  local attempt
  for attempt in 1 2 3 4 5; do
    "$@" && return 0
    echo "Waiting for Azure ($attempt/5)..." >&2
    sleep 15
  done
  "$@"
}

SP_ID=$(az ad sp list --filter "appId eq '$APP_ID'" --query "[0].id" -o tsv)
if [ -z "$SP_ID" ]; then
  SP_ID=$(retry az ad sp create --id "$APP_ID" --query id -o tsv)
fi

# --- certificate --------------------------------------------------------------
TAG="ha-$(printf %s "$CERT" | sha256sum | cut -c1-16)"
if [ "$(az ad app credential list --id "$APP_ID" --cert --query "length([?displayName=='$TAG'])" -o tsv)" = "0" ]; then
  echo "Adding the certificate..."
  PEM=$(mktemp)
  trap 'rm -f "$PEM"' EXIT
  {
    echo "-----BEGIN CERTIFICATE-----"
    fold -w 64 <<<"$CERT"
    echo "-----END CERTIFICATE-----"
  } >"$PEM"
  # --append keeps the current certificate working while you switch over.
  retry az ad app credential reset --id "$APP_ID" --cert "@$PEM" --display-name "$TAG" \
    --append -o none
fi

# --- role ---------------------------------------------------------------------
ROLE="Storage Blob Data Contributor"
SCOPE="$(az storage account show -g "$RG" -n "$ACCOUNT" --query id -o tsv)/blobServices/default/containers/$CONTAINER"
if [ "$(az role assignment list --scope "$SCOPE" --role "$ROLE" \
  --query "length([?principalId=='$SP_ID'])" -o tsv)" = "0" ]; then
  echo "Granting '$ROLE' on the container..."
  retry az role assignment create --assignee-object-id "$SP_ID" \
    --assignee-principal-type ServicePrincipal --role "$ROLE" --scope "$SCOPE" -o none
fi

cat <<EOF

Done. Enter these in Home Assistant:

  Directory (tenant) ID:   $TENANT_ID
  Application (client) ID: $APP_ID

Access can take up to 10 minutes to start working.
EOF
