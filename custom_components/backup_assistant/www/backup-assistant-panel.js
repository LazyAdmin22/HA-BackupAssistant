/*
 * Backup Assistant sidebar panel.
 * Plain web component (no build step, no external dependencies). Uses Home
 * Assistant theme variables so it follows light/dark themes.
 */

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);

const size = (bytes) => {
  if (bytes === null || bytes === undefined) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return i === 0 ? `${v} B` : `${v.toFixed(1)} ${units[i]}`;
};

const when = (iso) => {
  if (!iso) return "never";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "–" : d.toLocaleString();
};

const STATUS_LABEL = { ok: "OK", failed: "Failed", stale: "Stale", unreachable: "Unreachable" };

class BackupAssistantPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._data = null;
    this._error = null;
    this._busy = false;
    this._message = null;
    this._loaded = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (this._menuButton) this._menuButton.hass = hass;
    if (!this._loaded) {
      this._loaded = true;
      this._load();
    }
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menuButton) this._menuButton.narrow = narrow;
  }

  async _load() {
    this._error = null;
    this._render();
    try {
      this._data = await this._hass.callWS({ type: "backup_assistant/overview" });
    } catch (err) {
      this._error = err.message || String(err);
    }
    this._render();
  }

  _locationName(agentId) {
    const loc = this._data?.locations.find((l) => l.agent_id === agentId);
    return loc ? loc.name : agentId;
  }

  async _run(label, request) {
    this._busy = true;
    this._message = `${label}…`;
    this._render();
    try {
      const result = await this._hass.callWS(request);
      const errors = Object.entries(result?.agent_errors || {});
      this._message = errors.length
        ? `${label} finished with errors: ` +
          errors.map(([a, e]) => `${this._locationName(a)}: ${e}`).join("; ")
        : `${label} done.`;
    } catch (err) {
      this._message = `${label} failed: ${err.message || err}`;
    }
    this._busy = false;
    await this._load();
  }

  // ---------- dialogs ----------

  _openDialog(title, bodyHtml, confirmLabel, onConfirm, danger = false) {
    const dialog = this.shadowRoot.getElementById("dialog");
    dialog.innerHTML = `
      <form method="dialog">
        <h2>${esc(title)}</h2>
        <div class="dialog-body">${bodyHtml}</div>
        <div class="dialog-actions">
          <button value="cancel" class="secondary">Cancel</button>
          <button value="ok" class="${danger ? "danger" : "primary"}" id="confirm">${esc(confirmLabel)}</button>
        </div>
      </form>`;
    const confirm = dialog.querySelector("#confirm");
    const validate = () => {
      const typed = dialog.querySelector("[data-confirm-text]");
      confirm.disabled = typed ? typed.value.trim() !== typed.dataset.confirmText : false;
    };
    dialog.querySelectorAll("input").forEach((i) => i.addEventListener("input", validate));
    validate();
    dialog.onclose = () => {
      if (dialog.returnValue === "ok") onConfirm(dialog);
    };
    dialog.showModal();
  }

  _checkboxes(name, agentIds, checked) {
    return agentIds
      .map(
        (id) => `<label class="check"><input type="checkbox" name="${name}" value="${esc(id)}" ${checked ? "checked" : ""}> ${esc(this._locationName(id))}</label>`,
      )
      .join("");
  }

  _restore(backup) {
    const agents = Object.keys(backup.agents);
    const options = agents
      .map((id) => `<option value="${esc(id)}">${esc(this._locationName(id))}</option>`)
      .join("");
    this._openDialog(
      `Restore "${backup.name}"`,
      `<p>Home Assistant restarts and replaces its current configuration${backup.database_included ? ", history" : ""}${backup.addons.length ? " and add-ons" : ""} with this backup from ${esc(when(backup.date))}.</p>
       <label>Restore from <select id="agent">${options}</select></label>
       ${backup.database_included ? '<label class="check"><input type="checkbox" id="db" checked> Include history database</label>' : ""}
       <label>Encryption key <small>(leave empty to use the stored key)</small>
         <input type="password" id="password" autocomplete="off"></label>
       <label>Type <b>restore</b> to confirm <input id="typed" data-confirm-text="restore" autocomplete="off"></label>`,
      "Restore",
      (dialog) => {
        const request = {
          type: "backup_assistant/restore",
          backup_id: backup.backup_id,
          agent_id: dialog.querySelector("#agent").value,
          restore_database: dialog.querySelector("#db")?.checked ?? false,
        };
        const password = dialog.querySelector("#password").value;
        if (password) request.password = password;
        this._run("Restore", request);
      },
      true,
    );
  }

  _delete(backup) {
    const agents = Object.keys(backup.agents);
    this._openDialog(
      `Delete "${backup.name}"`,
      `<p>Choose the locations to delete this backup from.</p>
       ${this._checkboxes("agent", agents, true)}
       <label>Type <b>delete</b> to confirm <input data-confirm-text="delete" autocomplete="off"></label>`,
      "Delete",
      (dialog) => {
        const agentIds = [...dialog.querySelectorAll('input[name="agent"]:checked')].map((i) => i.value);
        if (agentIds.length) {
          this._run("Delete", {
            type: "backup_assistant/delete",
            backup_id: backup.backup_id,
            agent_ids: agentIds,
          });
        }
      },
      true,
    );
  }

  _copy(backup) {
    const have = Object.keys(backup.agents);
    const missing = this._data.locations
      .map((l) => l.agent_id)
      .filter((id) => !have.includes(id));
    if (!missing.length) {
      this._message = "This backup is already stored in every location.";
      this._render();
      return;
    }
    const options = have
      .map((id) => `<option value="${esc(id)}">${esc(this._locationName(id))}</option>`)
      .join("");
    this._openDialog(
      `Copy "${backup.name}"`,
      `<p>Copies the backup file as it is, so encryption is kept.</p>
       <label>Copy from <select id="source">${options}</select></label>
       <p>To:</p>${this._checkboxes("target", missing, false)}`,
      "Copy",
      (dialog) => {
        const targets = [...dialog.querySelectorAll('input[name="target"]:checked')].map((i) => i.value);
        if (targets.length) {
          this._run("Copy", {
            type: "backup_assistant/copy",
            backup_id: backup.backup_id,
            source_agent_id: dialog.querySelector("#source").value,
            target_agent_ids: targets,
          });
        }
      },
    );
  }

  // ---------- rendering ----------

  _renderSummary() {
    const { locations, summary, backups } = this._data;
    const problems = locations.filter((l) => l.status !== "ok").length;
    const card = (label, value, tone = "") =>
      `<div class="stat ${tone}"><div class="value">${esc(value)}</div><div class="label">${esc(label)}</div></div>`;
    return `<div class="stats">
      ${card("Locations", locations.length)}
      ${card("Locations with problems", problems, problems ? "bad" : "good")}
      ${card("Restore points", backups.length)}
      ${card("Backup runs (7 days)", summary.runs_7d)}
      ${card("Failed runs (7 days)", summary.failures_7d, summary.failures_7d ? "bad" : "good")}
    </div>`;
  }

  _renderLocations() {
    const rows = this._data.locations
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(
        (l) => `<tr>
          <td>${esc(l.name)}<div class="sub">${esc(l.domain)}</div></td>
          <td><span class="chip ${esc(l.status)}">${esc(STATUS_LABEL[l.status] || l.status)}</span></td>
          <td class="num">${l.reachable ? l.backup_count : "–"}</td>
          <td class="num">${l.reachable ? size(l.total_size) : "–"}</td>
          <td>${esc(when(l.newest_backup))}</td>
          <td>${esc(when(l.oldest_backup))}</td>
          <td>${esc(when(l.last_success))}</td>
        </tr>`,
      )
      .join("");
    return `<section><h2>Backup locations</h2><div class="scroll"><table>
      <thead><tr><th>Location</th><th>Status</th><th class="num">Backups</th><th class="num">Total size</th>
      <th>Newest</th><th>Oldest</th><th>Last successful upload</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="7">No backup locations.</td></tr>'}</tbody></table></div></section>`;
  }

  _renderMatrix() {
    const locations = this._data.locations;
    const head = locations.map((l) => `<th class="center">${esc(l.name)}</th>`).join("");
    const rows = this._data.backups
      .map((b, index) => {
        const sizes = Object.values(b.agents).map((a) => a.size);
        const cells = locations
          .map((l) => {
            const info = b.agents[l.agent_id];
            if (info) {
              return `<td class="center"><span class="yes" title="Stored${info.protected ? ", encrypted" : ""}">✓${info.protected ? " 🔒" : ""}</span></td>`;
            }
            if (b.failed_agent_ids.includes(l.agent_id)) {
              return '<td class="center"><span class="no" title="Upload failed">✗</span></td>';
            }
            return '<td class="center"><span class="none">–</span></td>';
          })
          .join("");
        return `<tr>
          <td>${esc(b.name)}<div class="sub">${esc(when(b.date))} · ${b.automatic ? "automatic" : "manual"} · ${esc(size(Math.max(...sizes, 0)))}${b.database_included ? "" : " · no database"}</div></td>
          ${cells}
          <td class="actions">
            <button data-action="restore" data-index="${index}" ${this._busy ? "disabled" : ""}>Restore</button>
            <button data-action="copy" data-index="${index}" class="secondary" ${this._busy ? "disabled" : ""}>Copy</button>
            <button data-action="delete" data-index="${index}" class="secondary danger-text" ${this._busy ? "disabled" : ""}>Delete</button>
          </td>
        </tr>`;
      })
      .join("");
    return `<section><h2>Restore points by location</h2>
      <p class="hint">✓ stored · 🔒 encrypted · ✗ upload failed · – not stored. Retention is managed in Settings → System → Backups.</p>
      <div class="scroll"><table><thead><tr><th>Backup</th>${head}<th></th></tr></thead>
      <tbody>${rows || `<tr><td colspan="${locations.length + 2}">No backups yet.</td></tr>`}</tbody></table></div></section>`;
  }

  _renderRuns() {
    const rows = this._data.runs
      .slice(0, 30)
      .map((r) => {
        const ok = r.state === "completed" && !r.failed_agents.length;
        const started = new Date(r.started).getTime();
        const finished = new Date(r.finished).getTime();
        const duration = Number.isFinite(finished - started) ? Math.round((finished - started) / 1000) : null;
        return `<tr>
          <td>${esc(when(r.finished))}</td>
          <td>${esc(r.name || "–")}${r.automatic ? '<div class="sub">automatic</div>' : ""}</td>
          <td><span class="chip ${ok ? "ok" : "failed"}">${ok ? "Succeeded" : "Failed"}</span>${r.reason ? `<div class="sub">${esc(r.reason)}</div>` : ""}</td>
          <td class="num">${duration === null ? "–" : `${duration} s`}</td>
          <td class="num">${esc(size(r.size))}</td>
          <td>${esc(r.failed_agents.map((a) => this._locationName(a)).join(", ") || "–")}</td>
        </tr>`;
      })
      .join("");
    return `<section><h2>Recent backup runs</h2><div class="scroll"><table>
      <thead><tr><th>Finished</th><th>Backup</th><th>Result</th><th class="num">Duration</th><th class="num">Size</th><th>Failed locations</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="6">No runs recorded yet. Runs are recorded from the moment monitoring is set up.</td></tr>'}</tbody></table></div></section>`;
  }

  _render() {
    let body;
    if (this._error) {
      body = `<div class="error">Could not load backup information: ${esc(this._error)}</div>`;
    } else if (!this._data) {
      body = '<div class="loading">Loading…</div>';
    } else {
      body = this._renderSummary() + this._renderLocations() + this._renderMatrix() + this._renderRuns();
    }
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <div class="toolbar">
        <span id="menu"></span>
        <div class="title">Backup Assistant</div>
        <button id="refresh" class="secondary" ${this._busy ? "disabled" : ""}>Refresh</button>
      </div>
      <div class="content">
        ${this._message ? `<div class="message">${esc(this._message)}</div>` : ""}
        ${body}
      </div>
      <dialog id="dialog"></dialog>`;

    this._menuButton = document.createElement("ha-menu-button");
    this._menuButton.hass = this._hass;
    this._menuButton.narrow = this._narrow;
    this.shadowRoot.getElementById("menu").appendChild(this._menuButton);
    this.shadowRoot.getElementById("refresh").addEventListener("click", () => this._load());
    this.shadowRoot.querySelectorAll("button[data-action]").forEach((button) => {
      button.addEventListener("click", () => {
        const backup = this._data.backups[Number(button.dataset.index)];
        this[`_${button.dataset.action}`](backup);
      });
    });
  }
}

const STYLE = `
  :host { display: block; background: var(--primary-background-color); color: var(--primary-text-color);
          min-height: 100vh; font-family: var(--paper-font-body1_-_font-family, inherit); }
  .toolbar { display: flex; align-items: center; gap: 8px; height: var(--header-height, 56px); padding: 0 12px;
             background: var(--app-header-background-color, var(--primary-color));
             color: var(--app-header-text-color, var(--text-primary-color)); }
  .title { flex: 1; font-size: 20px; }
  .content { padding: 16px; max-width: 1400px; margin: 0 auto; }
  section { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px);
            box-shadow: var(--ha-card-box-shadow, none); border: 1px solid var(--divider-color);
            padding: 16px; margin-bottom: 16px; }
  h2 { margin: 0 0 12px; font-size: 18px; font-weight: 500; }
  .hint, .sub { color: var(--secondary-text-color); font-size: 12px; }
  .hint { margin: -4px 0 12px; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .stat { background: var(--card-background-color); border: 1px solid var(--divider-color);
          border-radius: var(--ha-card-border-radius, 12px); padding: 12px 16px; }
  .stat .value { font-size: 28px; font-weight: 500; }
  .stat .label { color: var(--secondary-text-color); font-size: 13px; }
  .stat.bad .value { color: var(--error-color); }
  .scroll { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { padding: 8px; border-bottom: 1px solid var(--divider-color); text-align: left; vertical-align: top; }
  th { color: var(--secondary-text-color); font-weight: 500; white-space: nowrap; }
  .num { text-align: right; white-space: nowrap; }
  .center { text-align: center; }
  .actions { white-space: nowrap; text-align: right; }
  .chip { display: inline-block; padding: 2px 10px; border-radius: 12px; font-size: 12px; font-weight: 500; }
  .chip.ok { background: rgba(var(--rgb-success-color, 67,160,71), 0.15); color: var(--success-color, #43a047); }
  .chip.failed, .chip.unreachable { background: rgba(var(--rgb-error-color, 219,68,55), 0.15); color: var(--error-color); }
  .chip.stale { background: rgba(var(--rgb-warning-color, 255,166,0), 0.18); color: var(--warning-color, #ffa600); }
  .yes { color: var(--success-color, #43a047); }
  .no { color: var(--error-color); font-weight: bold; }
  .none { color: var(--disabled-text-color, #bdbdbd); }
  button { font: inherit; font-size: 13px; border: none; border-radius: 8px; padding: 6px 12px; cursor: pointer;
           background: var(--primary-color); color: var(--text-primary-color, #fff); }
  button.secondary { background: transparent; color: var(--primary-color); border: 1px solid var(--divider-color); }
  .toolbar button.secondary { color: inherit; border-color: currentColor; }
  button.danger { background: var(--error-color); color: #fff; }
  button.danger-text { color: var(--error-color); }
  button:disabled { opacity: 0.5; cursor: default; }
  .message { background: var(--card-background-color); border-left: 4px solid var(--primary-color);
             padding: 12px 16px; margin-bottom: 16px; border-radius: 4px; }
  .error { color: var(--error-color); padding: 16px; }
  .loading { padding: 32px; text-align: center; color: var(--secondary-text-color); }
  dialog { border: none; border-radius: 16px; padding: 24px; max-width: 480px; width: calc(100% - 48px);
           background: var(--card-background-color); color: var(--primary-text-color); }
  dialog::backdrop { background: rgba(0, 0, 0, 0.5); }
  dialog label { display: block; margin: 12px 0; }
  dialog label.check { margin: 6px 0; }
  dialog input:not([type=checkbox]), dialog select { display: block; width: 100%; box-sizing: border-box; margin-top: 4px;
           padding: 8px; font: inherit; border-radius: 8px; border: 1px solid var(--divider-color);
           background: var(--primary-background-color); color: var(--primary-text-color); }
  .dialog-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 20px; }
`;

customElements.define("backup-assistant-panel", BackupAssistantPanel);
